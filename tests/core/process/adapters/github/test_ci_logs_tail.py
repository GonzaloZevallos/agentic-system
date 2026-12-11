"""GH-1420: `GhCiLogs.job_log_tail`, the bounded tail of one job's whole log, with a fake tail
stream (no network, no `gh`)."""

from collections.abc import Sequence
from pathlib import Path

import pytest

from agentic.core.process.adapters.github.ci_logs import CI_LOG_JOB_BYTES, GhCiLogs
from agentic.core.process.adapters.github.run import StreamRead
from agentic.core.process.application.ports import GhCallLog
from agentic.core.process.domain.ci import CiReport, CiUnreadable
from agentic.core.process.domain.landing import CI_LOG_TIMEOUT_S

LINK = "https://github.com/o/r/actions/runs/123/job/456"


class TailStream:
    def __init__(self, answer: StreamRead | Exception) -> None:
        self.answer = answer
        self.calls: list[tuple[list[str], int, float]] = []

    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        max_bytes: int,
        timeout_s: float,
        calls: GhCallLog | None,
    ) -> StreamRead:
        self.calls.append((list(args), max_bytes, timeout_s))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def logs_over(stream: TailStream) -> GhCiLogs:
    def report(reference: str) -> CiReport | CiUnreadable:
        raise AssertionError("a tail read never asks for the report")

    return GhCiLogs(Path("."), report, flake_stream=stream)


def test_the_tail_is_read_with_the_exact_argv_cap_and_wait() -> None:
    stream = TailStream(StreamRead(b"a\nb\n", 0, 0, False))
    got = logs_over(stream).job_log_tail("e2e (1/6)", LINK)
    assert stream.calls == [
        (["run", "view", "123", "--job", "456", "--log"], CI_LOG_JOB_BYTES, CI_LOG_TIMEOUT_S)
    ]
    assert (got.job, got.link, got.text, got.cause, got.truncated_bytes) == (
        "e2e (1/6)",
        LINK,
        "a\nb\n",
        "read",
        0,
    )


@pytest.mark.parametrize("link", ["https://github.com/o/r/actions/runs/123", "", "https://x/y"])
def test_a_link_that_names_no_job_is_unreadable_without_a_call(link: str) -> None:
    stream = TailStream(StreamRead(b"a\n", 0, 0, False))
    got = logs_over(stream).job_log_tail("j", link)
    assert (got.cause, got.text, got.bytes) == ("unreadable", "", 0)
    assert stream.calls == []


@pytest.mark.parametrize(
    ("answer", "cause"),
    [
        pytest.param(StreamRead(b"partial", 0, 1, False), "unreadable", id="a run in progress"),
        pytest.param(StreamRead(b"partial", 0, -9, True), "timed_out", id="the wait ran out"),
        pytest.param(StreamRead(b" \n", 0, 0, False), "empty", id="nothing in it"),
        pytest.param(OSError("no gh"), "unreadable", id="gh is not there"),
        pytest.param(ValueError("bad"), "unreadable", id="a value error"),
    ],
)
def test_every_failure_is_a_closed_cause(answer: StreamRead | Exception, cause: str) -> None:
    got = logs_over(TailStream(answer)).job_log_tail("j", LINK)
    assert (got.cause, got.text) == (cause, "")


def test_a_truncated_tail_drops_the_partial_first_line_and_counts_it() -> None:
    stream = TailStream(StreamRead(b"rtial line\nwhole\nlast\n", 100, 0, False))
    got = logs_over(stream).job_log_tail("j", LINK)
    assert got.text == "whole\nlast\n"
    assert got.bytes == len(b"whole\nlast\n")
    assert got.truncated_bytes == 100 + len(b"rtial line\n")


def test_a_truncated_tail_with_no_newline_is_empty() -> None:
    got = logs_over(TailStream(StreamRead(b"one very long line", 5, 0, False))).job_log_tail(
        "j", LINK
    )
    assert (got.cause, got.text) == ("empty", "")
