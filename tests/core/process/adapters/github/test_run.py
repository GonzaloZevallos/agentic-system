"""`run.bounded_run` and `run.run_gh` (GH-266, ADR-0050)."""

import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentic.core.process.adapters.filesystem.budget_store import FilesystemBudgetStore
from agentic.core.process.adapters.github import run as run_module
from agentic.core.process.adapters.github.account import AccountBudget, AccountKeys
from agentic.core.process.adapters.github.gh_call_log import InProcessGhCallLog
from agentic.core.process.adapters.github.run import (
    GH_DRAIN_S,
    GH_EXEMPT_WAIT_MAX_S,
    GH_RATE_WAIT_MAX_S,
    GH_TRANSIENT_STATUSES,
    GhRetry,
    RateLimitLatch,
    _rate_limit_reset,
    bounded_run,
    http_status,
    parse_rate_limit,
    read_rate_limit_document,
    run_gh,
)
from agentic.core.process.application.ports import (
    TrackerCallFailed,
    TrackerRateLimited,
    TrackerRefused,
    TrackerTimedOut,
    TrackerTransient,
    TrackerTurnRefused,
    TrackerUnreachable,
    Turn,
    WriteGate,
)
from agentic.core.process.domain.github_access import GithubAccess
from agentic.core.process.domain.github_budget import Budget, ResourceBudget
from agentic.core.process.domain.rate_limit_wait import RateLimitReading
from tests.core.process.adapters.github.gh_fake import StubGate, gh_response


def _gh(run, *args, log=None, cwd=Path("."), latch=None):
    lines: list[str] = []
    return (
        lambda: run_gh(
            run,
            args or ("issue", "view", "7"),
            cwd=cwd,
            not_installed="no gh",
            failed=lambda stderr: f"failed: {stderr}",
            log=log or lines.append,
            latch=latch,
        ),
        lines,
    )


def _raising(error):
    def run(argv, **kwargs):
        raise error

    return run


# --- run_gh with a fake run ------------------------------------------------------------


def test_run_gh_passes_the_argv_and_never_a_timeout(tmp_path):
    seen = {}

    def run(argv, **kwargs):
        seen.update(argv=argv, kwargs=kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout=" out\n", stderr="")

    call, lines = _gh(run, "issue", "list", cwd=tmp_path)
    assert call() == "out"
    assert seen["argv"] == ["gh", "issue", "list"]
    assert seen["kwargs"] == {
        "cwd": tmp_path,
        "capture_output": True,
        "text": True,
        "check": True,
    }
    assert lines == []


def test_run_gh_a_timeout_writes_one_line_and_raises_tracker_timed_out():
    expired = subprocess.TimeoutExpired(["gh"], 60, output="secret body", stderr="secret stderr")
    call, lines = _gh(_raising(expired), "issue", "view", "229", "--json", "body")
    with pytest.raises(TrackerTimedOut) as raised:
        call()
    assert str(raised.value) == "gh issue view timed out after 60 s"
    assert raised.value.__cause__ is expired
    assert isinstance(raised.value, ValueError)
    assert lines == [
        "agentic: gh issue view timed out after 60 s; this read fails and the next round retries"
    ]
    assert "secret" not in lines[0] + str(raised.value)


def test_run_gh_a_timeout_is_never_the_failed_wording():
    call, _ = _gh(_raising(subprocess.TimeoutExpired(["gh"], 1.5)))
    with pytest.raises(TrackerTimedOut, match="after 1.5 s") as raised:
        call()
    assert "failed" not in str(raised.value)


def test_run_gh_default_log_is_flushed_stdout(capsys):
    with pytest.raises(TrackerTimedOut):
        run_gh(
            _raising(subprocess.TimeoutExpired(["gh"], 60)),
            ("pr", "list"),
            cwd=Path("."),
            not_installed="x",
            failed=str,
            latch=None,
        )
    captured = capsys.readouterr()
    assert captured.out.startswith("agentic: gh pr list timed out after 60 s")
    assert captured.err == ""


# Captured from the pinned gh 2.100.0 on exit 1: `GH_HOST=nonexistent.invalid gh api /`
# prints the same two lines for `api.github.com` (the incident, GH-290).
INCIDENT_STDERR = (
    "error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com"
)
CAPTURED_STDERR = (
    "error connecting to nonexistent.invalid\n"
    "check your internet connection or https://githubstatus.com\n"
)


@pytest.mark.parametrize("stderr", [INCIDENT_STDERR, CAPTURED_STDERR, INCIDENT_STDERR.upper()])
def test_run_gh_a_connect_failure_writes_one_line_and_raises_unreachable(stderr):
    error = subprocess.CalledProcessError(1, ["gh"], stderr=stderr)
    call, lines = _gh(_raising(error), "issue", "view", "7", "--json", "body")
    with pytest.raises(TrackerUnreachable) as raised:
        call()
    assert isinstance(raised.value, ValueError)
    assert raised.value.__cause__ is error
    assert lines == [
        "agentic: gh issue view could not reach GitHub (error connecting to); "
        "this read fails and the next round retries"
    ]
    assert "api.github.com" not in lines[0] + str(raised.value)
    assert "githubstatus" not in lines[0] + str(raised.value)


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [
        (1, "Could not resolve to an Issue with the number of 9"),
        (4, INCIDENT_STDERR),
        (1, ""),
    ],
)
def test_run_gh_other_failures_stay_the_plain_failed_wording(returncode, stderr):
    error = subprocess.CalledProcessError(returncode, ["gh"], stderr=stderr)
    call, lines = _gh(_raising(error))
    with pytest.raises(ValueError) as raised:
        call()
    assert type(raised.value) is ValueError
    assert str(raised.value) == f"failed: {stderr.strip()}"
    assert lines == []


def test_run_gh_a_failure_in_the_bare_form_carries_its_status():
    # go-gh v2.16.0 `HTTPError.Error()`, built from the source, not captured.
    stderr = "HTTP 401: Bad credentials (https://api.github.com/graphql)"
    call, lines = _gh(_raising(subprocess.CalledProcessError(1, ["gh"], stderr=stderr)))
    with pytest.raises(ValueError) as raised:
        call()
    assert type(raised.value) is ValueError
    assert str(raised.value) == f"failed: {stderr} (HTTP 401)"
    assert lines == []


def test_run_gh_translates_the_other_failures_with_each_callers_wording():
    call, _ = _gh(_raising(FileNotFoundError("gh")))
    with pytest.raises(ValueError, match="^no gh$") as missing:
        call()
    assert isinstance(missing.value.__cause__, FileNotFoundError)
    call, _ = _gh(_raising(subprocess.CalledProcessError(1, ["gh"], stderr=" boom \n")))
    with pytest.raises(ValueError, match="^failed: boom$") as failed:
        call()
    assert not isinstance(failed.value, TrackerTimedOut)


# --- bounded_run keeps the subprocess.run contract -------------------------------------


@pytest.mark.parametrize(
    "script",
    [
        "print('hello')",
        "import sys; print('out'); print('err', file=sys.stderr); sys.exit(0)",
    ],
)
def test_bounded_run_returns_what_subprocess_run_returns(script, tmp_path):
    argv = [sys.executable, "-c", script]
    kwargs = {"cwd": tmp_path, "capture_output": True, "text": True, "check": True}
    ours, theirs = bounded_run(argv, **kwargs), subprocess.run(argv, **kwargs)
    assert (ours.args, ours.returncode, ours.stdout, ours.stderr) == (
        theirs.args,
        theirs.returncode,
        theirs.stdout,
        theirs.stderr,
    )


def test_bounded_run_raises_called_process_error_with_stdout_and_stderr(tmp_path):
    argv = [
        sys.executable,
        "-c",
        "import sys; print('o'); print('e', file=sys.stderr); sys.exit(3)",
    ]
    with pytest.raises(subprocess.CalledProcessError) as raised:
        bounded_run(argv, cwd=tmp_path, capture_output=True, text=True, check=True)
    assert (raised.value.returncode, raised.value.stdout, raised.value.stderr) == (3, "o\n", "e\n")
    unchecked = bounded_run(argv, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert unchecked.returncode == 3


def test_bounded_run_lets_a_missing_binary_through(tmp_path):
    with pytest.raises(FileNotFoundError):
        bounded_run(
            ["no-such-binary-gh266"], cwd=tmp_path, capture_output=True, text=True, check=True
        )


def test_bounded_run_non_utf8_output_fails_as_subprocess_run_does(tmp_path):
    argv = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')"]
    kwargs = {"cwd": tmp_path, "capture_output": True, "text": True, "check": True}
    with pytest.raises(UnicodeDecodeError):
        subprocess.run(argv, **kwargs)
    with pytest.raises(UnicodeDecodeError):
        bounded_run(argv, **kwargs)


# --- bounded_run against a real stall --------------------------------------------------


def _alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_stalled_call_raises_and_its_whole_process_group_dies(tmp_path):
    pidfile = tmp_path / "pgid"
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        bounded_run(
            ["sh", "-c", 'echo $$ > "$1"; sleep 30 & wait', "_", str(pidfile)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
            timeout_s=0.2,
        )
    assert raised.value.timeout == 0.2
    assert time.monotonic() - started < 0.2 + 2 * GH_DRAIN_S + 2
    pgid = int(pidfile.read_text())
    deadline = time.monotonic() + 5
    while _alive(pgid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pgid)


def test_a_stalled_call_whose_child_left_the_group_is_still_bounded(tmp_path):
    pidfile = tmp_path / "stray"
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            bounded_run(
                ["sh", "-c", 'setsid sleep 30 & echo $! > "$1"; wait', "_", str(pidfile)],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                check=True,
                timeout_s=0.2,
            )
        assert time.monotonic() - started < 0.2 + 2 * GH_DRAIN_S + 2
    finally:
        if pidfile.exists() and pidfile.read_text().strip():
            try:
                os.kill(int(pidfile.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


# --- run_gh with a retry policy (GH-389) -------------------------------------------------

BAD_GATEWAY = 'gh issue comment failed: non-200 OK status code: 502 Bad Gateway body: "<html>"'
RATE_LIMITED = "gh: API rate limit exceeded for user ID 1. (HTTP 403)"


class _Clock:
    """A clock the injected `sleep` moves, so no test waits for real."""

    def __init__(self, start: float = 1_000.0):
        self.t = start
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


class _Stop:
    def __init__(self, after: int | None = None, clock: _Clock | None = None):
        self.after, self.clock = after, clock

    def is_set(self) -> bool:
        return self.after is not None and len(self.clock.sleeps) >= self.after

    def set(self) -> None:  # pragma: no cover - the policy only reads it
        raise AssertionError


def _script(*outcomes):
    """A fake `run`: each call plays the next outcome (an exception is raised, a string is
    the stdout); the argv of every call is kept."""
    calls: list[list[str]] = []
    queue = list(outcomes)

    def run(argv, **kwargs):
        calls.append(list(argv))
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(argv, 0, stdout=outcome, stderr="")

    run.calls = calls  # type: ignore[attr-defined]
    return run


def _failed(stderr, code=1):
    return subprocess.CalledProcessError(code, ["gh"], output="", stderr=stderr)


def _policy(clock, *, cap=900, stop=None):
    from agentic.core.process.adapters.github.run import GhRetry

    return GhRetry(max_wait_s=cap, sleep=clock.sleep, now=clock.now, stop=stop)


def _retrying(
    run, clock, *, cap=900, stop=None, read=False, args=("issue", "comment", "7"), latch=None
):
    lines: list[str] = []
    call = lambda: run_gh(  # noqa: E731
        run,
        args,
        cwd=Path("."),
        not_installed="no gh",
        failed=lambda stderr: f"failed: {stderr}",
        log=lines.append,
        latch=latch,
        retry=_policy(clock, cap=cap, stop=stop),
        retry_timeouts=read,
    )
    return call, lines


def test_a_502_then_success_returns_the_stdout_after_the_backoff():
    clock = _Clock()
    run = _script(_failed(BAD_GATEWAY), " ok\n")
    call, lines = _retrying(run, clock)
    assert call() == "ok"
    assert len(run.calls) == 2
    assert sum(clock.sleeps) == 2
    assert len(lines) == 1 and "gh issue comment" in lines[0] and "502" not in lines[0]


def test_a_persistent_502_is_transient_after_three_attempts_and_names_no_stderr():
    from agentic.core.process.application.ports import TrackerTransient

    clock = _Clock()
    run = _script(*[_failed(BAD_GATEWAY)] * 3)
    call, lines = _retrying(run, clock)
    with pytest.raises(TrackerTransient) as raised:
        call()
    assert len(run.calls) == 3
    assert sum(clock.sleeps) == 2 + 8
    assert "Bad Gateway" not in str(raised.value) and "3 attempts" in str(raised.value)
    assert isinstance(raised.value, ValueError)
    assert len(lines) == 2 and all("Bad Gateway" not in line for line in lines)


def test_an_unrecognised_failure_is_refused_at_once_and_never_retried():
    from agentic.core.process.application.ports import TrackerRefused

    clock = _Clock()
    run = _script(_failed("HTTP 404: Not Found"))
    call, lines = _retrying(run, clock)
    with pytest.raises(TrackerRefused, match="failed: HTTP 404"):
        call()
    assert len(run.calls) == 1 and clock.sleeps == [] and lines == []


def test_an_auth_failure_is_never_retried_even_with_a_marker_in_it():
    clock = _Clock()
    run = _script(_failed("error connecting to api.github.com", code=4))
    call, _ = _retrying(run, clock)
    with pytest.raises(ValueError, match="failed:"):
        call()
    assert len(run.calls) == 1 and clock.sleeps == []


def test_an_unreachable_github_retries_under_the_policy_and_ends_unreachable():
    clock = _Clock()
    run = _script(*[_failed("error connecting to api.github.com")] * 3)
    call, _ = _retrying(run, clock)
    with pytest.raises(TrackerUnreachable):
        call()
    assert len(run.calls) == 3


def test_a_missing_gh_is_never_retried():
    clock = _Clock()
    run = _script(FileNotFoundError("gh"))
    call, _ = _retrying(run, clock)
    with pytest.raises(ValueError, match="no gh") as raised:
        call()
    assert type(raised.value) is ValueError and clock.sleeps == []


def test_a_read_timeout_is_retried_and_a_write_timeout_is_not():
    expired = subprocess.TimeoutExpired(["gh"], 60)
    clock = _Clock()
    read = _script(expired, "[]")
    call, _ = _retrying(read, clock, read=True, args=("issue", "list"))
    assert call() == "[]" and len(read.calls) == 2

    write = _script(expired, "never")
    call, lines = _retrying(write, _Clock(), read=False)
    with pytest.raises(TrackerTimedOut, match="timed out after 60 s"):
        call()
    assert len(write.calls) == 1
    assert lines == [
        "agentic: gh issue comment timed out after 60 s; this read fails and the next round retries"
    ]


def test_a_rate_limit_waits_until_the_reset_the_api_gives():
    clock = _Clock(1_000)
    limits = json.dumps(
        {
            "resources": {
                "core": {"remaining": 0, "reset": 1_040},
                "graphql": {"remaining": 0, "reset": 1_090},
                "search": {"remaining": 30, "reset": 5_000},
            }
        }
    )
    run = _script(_failed(RATE_LIMITED), limits, "done")
    call, lines = _retrying(run, clock)
    assert call() == "done"
    assert run.calls[1] == ["gh", "api", "rate_limit"]
    assert sum(clock.sleeps) == pytest.approx(90)
    assert all(step <= 1 for step in clock.sleeps)
    assert len(lines) == 1 and "rate limit" in lines[0]


def test_the_rate_limit_read_has_no_policy_of_its_own():
    # The read answers a rate limit too: it must fall back to the backoff, not recurse.
    clock = _Clock()
    run = _script(_failed(RATE_LIMITED), _failed(RATE_LIMITED), "done")
    call, _ = _retrying(run, clock)
    assert call() == "done"
    assert [c for c in run.calls if c[1:] == ["api", "rate_limit"]] == [["gh", "api", "rate_limit"]]
    assert sum(clock.sleeps) == 2


def test_a_rate_limit_with_no_resource_at_zero_uses_the_backoff():
    clock = _Clock()
    run = _script(
        _failed(RATE_LIMITED), '{"resources": {"core": {"remaining": 5, "reset": 1}}}', "x"
    )
    call, _ = _retrying(run, clock)
    assert call() == "x" and sum(clock.sleeps) == 2


def test_a_reset_over_the_cap_raises_rate_limited_without_sleeping():
    from agentic.core.process.application.ports import TrackerRateLimited

    clock = _Clock(1_000)
    run = _script(_failed(RATE_LIMITED), '{"resources": {"core": {"remaining": 0, "reset": 1100}}}')
    call, _ = _retrying(run, clock, cap=60)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert clock.sleeps == [] and "60 s" in str(raised.value)
    assert "API rate limit" not in str(raised.value)


def test_a_stop_flag_set_during_a_wait_ends_it_early_with_the_original_class():
    from agentic.core.process.application.ports import TrackerTransient

    clock = _Clock()
    stop = _Stop(after=1, clock=clock)
    run = _script(_failed(BAD_GATEWAY), "never")
    call, _ = _retrying(run, clock, stop=stop)
    with pytest.raises(TrackerTransient):
        call()
    assert len(run.calls) == 1
    assert sum(clock.sleeps) == 1


def test_a_wait_never_exceeds_the_cap():
    clock = _Clock()
    run = _script(*[_failed(BAD_GATEWAY)] * 3)
    call, _ = _retrying(run, clock, cap=1.5)
    with pytest.raises(ValueError):
        call()
    assert sum(clock.sleeps) == pytest.approx(3.0)  # two waits of at most the cap


def test_without_a_policy_a_502_is_the_same_value_error_and_writes_no_line():
    call, lines = _gh(_raising(_failed(BAD_GATEWAY)), "issue", "comment", "7")
    with pytest.raises(ValueError) as raised:
        call()
    assert str(raised.value) == f"failed: {BAD_GATEWAY} (HTTP 502)"
    assert not isinstance(raised.value, TrackerCallFailed)
    assert lines == []


# --- the HTTP status gh prints (GH-438) ---------------------------------------------------


@pytest.mark.parametrize(
    ("stderr", "status"),
    [
        ("gh: HTTP 502", 502),
        ("gh: Not Found (HTTP 404)", 404),
        ("gh: Server Error (HTTP 503)\n", 503),
        (BAD_GATEWAY, 502),
        ("non-200 OK status code: 504 Gateway Timeout body: x", 504),
        ("gh: API rate limit exceeded for user ID 1. (HTTP 403)", 403),
        ("", None),
        # The bare form, from the pinned source: go-gh v2.16.0 `pkg/api/errors.go`,
        # `HTTPError.Error()`, which `gh repo view` prints as is (`internal/ghcmd/cmd.go`,
        # `printError`). Built from those format strings, not captured.
        ("HTTP 500: 500 Internal Server Error (https://api.github.com/graphql)", 500),
        ("HTTP 502 (https://api.github.com/graphql)", 502),
        ("HTTP 401: Bad credentials", 401),
        ("HTTP 503: first line (https://api.github.com/graphql)\nsecond line", 503),
        ("a warning\nHTTP 504: Gateway Timeout (https://api.github.com/graphql)", 504),
        ("the server said HTTP 500: no (https://api.github.com/graphql)", None),
        ("  HTTP 500: indented", None),
        ("HTTP 500 is what it answered", None),
        ("HTTP 5000: no", None),
        ("error connecting to api.github.com", None),
        ("gh: Not Found (HTTP 4040)", None),
        ("gh: Not Found (HTTP 40)", None),
    ],
)
def test_http_status_reads_the_forms_gh_prints_and_nothing_else(stderr, status):
    assert http_status(stderr) == status


def test_the_transient_statuses_are_500_and_the_gateway_errors():
    assert GH_TRANSIENT_STATUSES == frozenset({500, 502, 503, 504})


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_gateway_status_is_retried_and_ends_transient_with_the_status(status):
    clock = _Clock()
    run = _script(*[_failed(f"gh: Server Error (HTTP {status})")] * 3)
    call, lines = _retrying(run, clock)
    with pytest.raises(TrackerTransient) as raised:
        call()
    assert len(run.calls) == 3
    assert str(raised.value).endswith(f"on each of 3 attempts (HTTP {status})")
    assert raised.value.status == status
    assert all("Server Error" not in line for line in lines)


def test_a_gateway_status_then_success_is_retried():
    clock = _Clock()
    run = _script(_failed("gh: Service Unavailable (HTTP 503)"), "ok")
    call, _ = _retrying(run, clock)
    assert call() == "ok" and len(run.calls) == 2


@pytest.mark.parametrize("status", [503, 504])
def test_without_a_policy_a_gateway_status_fails_at_once_with_the_suffix(status):
    stderr = f"gh: Unavailable (HTTP {status})"
    call, lines = _gh(_raising(_failed(stderr)))
    with pytest.raises(ValueError) as raised:
        call()
    assert type(raised.value) is ValueError
    assert str(raised.value) == f"failed: {stderr} (HTTP {status})"
    assert lines == []


def test_a_500_in_the_bare_form_then_success_is_retried():
    # go-gh v2.16.0 `HTTPError.Error()`, built from the source, not captured.
    clock = _Clock()
    run = _script(_failed("HTTP 500 (https://api.github.com/graphql)"), "ok")
    call, _ = _retrying(run, clock)
    assert call() == "ok" and len(run.calls) == 2


def test_a_4xx_in_the_bare_form_is_refused_and_not_retried():
    clock = _Clock()
    run = _script(_failed("HTTP 404: Not Found (https://api.github.com/graphql)"))
    call, lines = _retrying(run, clock)
    with pytest.raises(TrackerRefused) as raised:
        call()
    assert raised.value.status == 404
    assert len(run.calls) == 1 and lines == []


def test_a_refusal_under_a_policy_carries_its_status():
    clock = _Clock()
    run = _script(_failed("gh: Not Found (HTTP 404)"))
    call, lines = _retrying(run, clock)
    with pytest.raises(TrackerRefused) as raised:
        call()
    assert raised.value.status == 404
    assert str(raised.value) == "failed: gh: Not Found (HTTP 404) (HTTP 404)"
    assert len(run.calls) == 1 and lines == []


def test_a_refusal_without_a_status_has_none_and_no_suffix():
    clock = _Clock()
    run = _script(_failed("Could not resolve to an Issue with the number of 9"))
    call, _ = _retrying(run, clock)
    with pytest.raises(TrackerRefused) as raised:
        call()
    assert raised.value.status is None
    assert str(raised.value) == "failed: Could not resolve to an Issue with the number of 9"


def test_a_rate_limit_that_runs_out_carries_the_status_and_a_timeout_none():
    from agentic.core.process.application.ports import TrackerRateLimited

    clock = _Clock(1_000)
    run = _script(_failed(RATE_LIMITED), '{"resources": {"core": {"remaining": 0, "reset": 1100}}}')
    call, _ = _retrying(run, clock, cap=60)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.status == 403 and str(raised.value).endswith("(HTTP 403)")

    timed = _script(*[subprocess.TimeoutExpired(["gh"], 60)] * 3)
    call, _ = _retrying(timed, _Clock(), read=True, args=("issue", "list"))
    with pytest.raises(TrackerTimedOut) as raised:
        call()
    assert raised.value.status is None and "(HTTP" not in str(raised.value)


def test_the_status_exceptions_still_build_from_a_message_alone():
    assert TrackerTransient("m").status is None
    assert TrackerRefused("m").status is None
    assert TrackerRefused("m", status=404).status == 404


# --- the rate limit as TrackerRateLimited and the latch (GH-996) ---------------------------

GRAPHQL_LIMITED = "GraphQL: API rate limit already exceeded for user ID 1."
SECONDARY = "gh: You have exceeded a secondary rate limit. (HTTP 403)"
UNREACHABLE = "error connecting to api.github.com\ncheck your internet connection"
_LOG_LINE = (
    "agentic: gh issue view met the GitHub rate limit; this read fails and the next round retries"
)


@pytest.mark.parametrize(
    ("stderr", "code", "expected", "status"),
    [
        (RATE_LIMITED, 1, TrackerRateLimited, 403),
        (GRAPHQL_LIMITED, 1, TrackerRateLimited, None),
        (UNREACHABLE, 1, TrackerUnreachable, None),
        (BAD_GATEWAY, 1, ValueError, 502),
        (RATE_LIMITED, 4, ValueError, 403),
        (SECONDARY, 1, ValueError, 403),
    ],
)
def test_without_a_policy_only_a_rate_limit_is_tracker_rate_limited(stderr, code, expected, status):
    latch = RateLimitLatch()
    call, lines = _gh(_raising(_failed(stderr, code)), latch=latch)
    with pytest.raises(ValueError) as raised:
        call()
    assert type(raised.value) is expected
    assert getattr(raised.value, "status", status) == status
    assert latch.take() is (expected is TrackerRateLimited)
    if expected is TrackerRateLimited:
        suffix = "" if status is None else f" (HTTP {status})"
        assert str(raised.value) == f"gh issue view met the GitHub rate limit{suffix}"
        assert lines == [_LOG_LINE]
        assert "user ID" not in lines[0] + str(raised.value)
    elif expected is TrackerUnreachable:
        assert str(raised.value) == "gh issue view could not reach GitHub (error connecting to)"
    else:
        assert str(raised.value) == f"failed: {stderr} (HTTP {status})"
        assert lines == []


def _limits(reset):
    return json.dumps({"resources": {"graphql": {"remaining": 0, "reset": reset}}})


@pytest.mark.parametrize("cap", [GH_RATE_WAIT_MAX_S, GH_EXEMPT_WAIT_MAX_S, 30])
def test_the_graphql_literal_waits_for_a_reset_within_each_cap(cap):
    clock, latch = _Clock(1_000), RateLimitLatch()
    run = _script(_failed(GRAPHQL_LIMITED), _limits(1_000 + cap), "done")
    call, _ = _retrying(run, clock, cap=cap, latch=latch)
    assert call() == "done"
    assert sum(clock.sleeps) == pytest.approx(cap)
    assert latch.take() is False  # a retried success never marks


@pytest.mark.parametrize("cap", [GH_RATE_WAIT_MAX_S, GH_EXEMPT_WAIT_MAX_S, 30])
def test_the_graphql_literal_with_a_reset_beyond_the_cap_raises_without_sleeping(cap):
    clock, latch = _Clock(1_000), RateLimitLatch()
    run = _script(_failed(GRAPHQL_LIMITED), _limits(1_000 + cap + 1))
    call, _ = _retrying(run, clock, cap=cap, latch=latch)
    with pytest.raises(TrackerRateLimited):
        call()
    assert clock.sleeps == []
    assert latch.take() is True


def test_every_ending_limit_marks_the_latch_and_a_stopped_wait_still_raises():
    clock, latch = _Clock(1_000), RateLimitLatch()
    # three attempts, each followed (but the last) by a failing rate_limit read: five calls
    run = _script(*[_failed(RATE_LIMITED)] * 5)
    call, _ = _retrying(run, clock, latch=latch)
    with pytest.raises(TrackerRateLimited, match="on each of 3 attempts"):
        call()
    assert latch.take() is True and latch.take() is False

    stopping = _Clock(1_000)
    run = _script(_failed(GRAPHQL_LIMITED), _limits(1_050), "never")
    call, _ = _retrying(run, stopping, stop=_Stop(after=1, clock=stopping), latch=latch)
    with pytest.raises(TrackerRateLimited, match="stopped"):
        call()
    assert sum(stopping.sleeps) == 1 and latch.take() is True


def test_a_failing_rate_limit_read_leaves_the_latch_clear_after_a_retried_success():
    clock, latch = _Clock(), RateLimitLatch()
    run = _script(_failed(GRAPHQL_LIMITED), _failed(RATE_LIMITED), "done")
    call, _ = _retrying(run, clock, latch=latch)
    assert call() == "done"
    assert latch.take() is False


def test_a_transient_that_runs_out_leaves_the_latch_clear():
    latch = RateLimitLatch()
    call, _ = _retrying(_script(*[_failed(BAD_GATEWAY)] * 3), _Clock(), latch=latch)
    with pytest.raises(TrackerTransient):
        call()
    assert latch.take() is False


def test_take_reads_and_clears_in_one_step():
    latch = RateLimitLatch()
    assert latch.take() is False
    latch.mark()
    latch.mark()
    assert [latch.take(), latch.take()] == [True, False]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("not json", None),
        ("[]", None),
        ('{"resources": {"core": {"remaining": 0}}}', None),
        ('{"resources": {"core": {"remaining": 5, "reset": 1}}}', None),
        (
            '{"resources": {"core": {"remaining": 0, "reset": 40},'
            ' "graphql": {"remaining": 0, "reset": 90}, "search": {"remaining": 3, "reset": 9}}}',
            90.0,
        ),
    ],
)
def test_rate_limit_reset_keeps_its_results(raw, expected):
    assert _rate_limit_reset(_script(raw), Path(".")) == expected


def test_rate_limit_reset_counts_one_api_call_and_never_marks_a_latch():
    calls = InProcessGhCallLog()
    run = _script('{"resources": {"core": {"remaining": 0, "reset": 7}}}')
    assert _rate_limit_reset(run, Path("."), calls) == 7.0
    assert calls.drain()["api"] == 1
    assert run.calls == [["gh", "api", "rate_limit"]]


# --- the rate_limit document and its reading (GH-1157) -------------------------------------


def test_parse_rate_limit_reads_every_resource():
    document = {
        "resources": {
            "core": {"remaining": 0, "reset": 40, "limit": 5000},
            "graphql": {"remaining": 12, "reset": 90.5},
        }
    }
    assert parse_rate_limit(document) == RateLimitReading(
        {"core": (0, 40.0), "graphql": (12, 90.5)}
    )


def test_parse_rate_limit_of_no_resources_is_an_empty_reading():
    assert parse_rate_limit({"resources": {}}) == RateLimitReading({})


@pytest.mark.parametrize(
    "document",
    [
        None,
        "text",
        [],
        {},
        {"resources": []},
        {"resources": {"core": "x"}},
        {"resources": {"core": {"reset": 1}}},
        {"resources": {"core": {"remaining": 0}}},
        {"resources": {"core": {"remaining": "0", "reset": 1}}},
        {"resources": {"core": {"remaining": 0, "reset": "soon"}}},
        {"resources": {"core": {"remaining": True, "reset": 1}}},
        # One good resource does not save a document with a bad one.
        {"resources": {"core": {"remaining": 0, "reset": 1}, "search": {"remaining": 1}}},
    ],
)
def test_parse_rate_limit_rejects_a_malformed_document_whole(document):
    assert parse_rate_limit(document) is None


def test_read_rate_limit_document_runs_gh_api_rate_limit_once_and_counts_it():
    run = _script('{"resources": {}}')
    calls = InProcessGhCallLog()
    assert read_rate_limit_document(run, Path("."), calls=calls) == {"resources": {}}
    assert run.calls == [["gh", "api", "rate_limit"]]
    assert calls.drain()["api"] == 1


@pytest.mark.parametrize(
    "outcome",
    [
        "not json",
        subprocess.CalledProcessError(1, ["gh"], stderr="API rate limit exceeded (HTTP 403)"),
        FileNotFoundError(),
        subprocess.TimeoutExpired(["gh"], 5),
    ],
)
def test_read_rate_limit_document_is_none_when_gh_fails_or_prints_no_json(outcome):
    assert read_rate_limit_document(_script(outcome), Path("."), calls=None) is None


# --- the reset a rate limit carries (GH-1031) ----------------------------------------------


def _reset_json(reset):
    return json.dumps({"resources": {"core": {"remaining": 0, "reset": reset}}})


def test_a_reset_over_the_cap_carries_the_instant_it_read():
    from datetime import UTC, datetime

    from agentic.core.process.application.ports import TrackerRateLimited

    clock = _Clock(1_000)
    run = _script(_failed(RATE_LIMITED), _reset_json(1100))
    call, _ = _retrying(run, clock, cap=60)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at == datetime.fromtimestamp(1100, UTC)
    assert raised.value.resets_at.utcoffset().total_seconds() == 0
    assert clock.sleeps == []


def test_exhausted_rate_limited_attempts_carry_the_last_reset_read():
    from datetime import UTC, datetime

    from agentic.core.process.application.ports import TrackerRateLimited

    clock = _Clock(1_000)
    run = _script(
        _failed(RATE_LIMITED),
        _reset_json(1010),
        _failed(RATE_LIMITED),
        _reset_json(1030),
        _failed(RATE_LIMITED),
    )
    call, _ = _retrying(run, clock)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at == datetime.fromtimestamp(1030, UTC)
    reads = [c for c in run.calls if c[1:] == ["api", "rate_limit"]]
    assert len(reads) == 2
    assert len(run.calls) == 5


def test_a_stopped_rate_limit_wait_carries_no_reset():
    from agentic.core.process.application.ports import TrackerRateLimited

    clock = _Clock(1_000)
    stop = _Stop(after=1, clock=clock)
    run = _script(_failed(RATE_LIMITED), _reset_json(1050), "never")
    call, _ = _retrying(run, clock, stop=stop)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at is None


@pytest.mark.parametrize("read", ["rate limited", "bad json"])
def test_a_failed_rate_limit_read_carries_no_reset(read):
    from agentic.core.process.application.ports import TrackerRateLimited

    unreadable = _failed(RATE_LIMITED) if read == "rate limited" else "not json"
    run = _script(*[_failed(RATE_LIMITED), unreadable] * 2, _failed(RATE_LIMITED))
    call, _ = _retrying(run, _Clock())
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at is None


def test_rate_limited_builds_from_a_message_alone_and_keeps_status():
    from agentic.core.process.application.ports import TrackerRateLimited

    assert TrackerRateLimited("m").resets_at is None
    assert TrackerRateLimited("m", status=403).status == 403
    assert TrackerRateLimited("m", status=403).resets_at is None


# --- the access keyword and the header-wait path (GH-1091, ADR-0107) ---------------------


def _http_failed(status, headers, stderr, code=1):
    """A failed `gh api -i`: the exception carries what `gh_response` prints as its stdout."""
    stdout = gh_response(status, headers, "{}").stdout
    return subprocess.CalledProcessError(code, ["gh"], output=stdout, stderr=stderr)


BAD_GATEWAY = "gh: HTTP 502"


def _accessing(run, clock, *, cap=900, read=False, access=None):
    lines: list[str] = []
    call = lambda: run_gh(  # noqa: E731
        run,
        ("api", "-i", "/x"),
        cwd=Path("."),
        not_installed="no gh",
        latch=None,
        failed=lambda stderr: f"failed: {stderr}",
        log=lines.append,
        retry=_policy(clock, cap=cap),
        retry_timeouts=read,
        access=GithubAccess() if access is None else access,
    )
    return call, lines


def test_a_502_with_retry_after_waits_the_header_value():
    clock = _Clock()
    run = _script(_http_failed(502, [("Retry-After", "7")], BAD_GATEWAY), "done")
    call, lines = _accessing(run, clock)
    assert call() == "done"
    assert sum(clock.sleeps) == pytest.approx(7)
    assert lines == [
        "agentic: gh api -i met a transient GitHub error; retrying in 7 s (attempt 1/3)"
    ]


def test_a_502_with_no_header_wait_uses_the_backoff_under_access():
    clock = _Clock()
    run = _script(_http_failed(502, [("Content-Type", "text/plain")], BAD_GATEWAY), "done")
    call, _ = _accessing(run, clock)
    assert call() == "done" and sum(clock.sleeps) == 2


def test_a_502_with_a_reset_header_waits_until_it():
    clock = _Clock(1_000)
    run = _script(_http_failed(502, [("X-RateLimit-Reset", "1005")], BAD_GATEWAY), "done")
    call, _ = _accessing(run, clock)
    assert call() == "done" and sum(clock.sleeps) == pytest.approx(5)


def test_a_primary_limit_403_with_a_successful_read_keeps_resets_at_from_the_read():
    clock = _Clock(1_000)
    failure = _http_failed(403, [("Retry-After", "5")], RATE_LIMITED)
    run = _script(failure, _reset_json(1_050), failure, _reset_json(1_050), failure)
    call, _ = _accessing(run, clock)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at == datetime.fromtimestamp(1_050, UTC)
    assert sum(clock.sleeps) == pytest.approx(50)  # the second reset has passed: no wait


def test_a_primary_limit_403_with_a_successful_read_waits_the_read_not_the_header():
    clock = _Clock(1_000)
    run = _script(
        _http_failed(403, [("Retry-After", "5")], RATE_LIMITED), _reset_json(1_040), "done"
    )
    call, _ = _accessing(run, clock)
    assert call() == "done" and sum(clock.sleeps) == pytest.approx(40)


def test_a_primary_limit_403_whose_read_failed_falls_to_the_header_and_sets_no_reset():
    clock = _Clock(1_000)
    failure = _http_failed(403, [("Retry-After", "5")], RATE_LIMITED)
    run = _script(failure, _failed(RATE_LIMITED), failure, _failed(RATE_LIMITED), failure)
    call, _ = _accessing(run, clock)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert sum(clock.sleeps) == pytest.approx(10)
    assert raised.value.resets_at is None


def test_a_secondary_403_with_retry_after_stays_refused():
    clock = _Clock()
    run = _script(_http_failed(403, [("Retry-After", "5")], SECONDARY))
    call, lines = _accessing(run, clock)
    with pytest.raises(TrackerRefused) as raised:
        call()
    assert raised.value.status == 403 and clock.sleeps == [] and lines == []
    assert len(run.calls) == 1


def test_a_transient_header_wait_over_the_bound_gives_up_without_sleeping():
    clock = _Clock()
    run = _script(_http_failed(502, [("Retry-After", "120")], BAD_GATEWAY), "never")
    call, lines = _accessing(run, clock, cap=60)
    with pytest.raises(TrackerTransient) as raised:
        call()
    assert str(raised.value) == (
        "gh api -i met a transient GitHub error; GitHub asked to wait 120 s, "
        "over the 60 s bound (HTTP 502)"
    )
    assert raised.value.status == 502
    assert clock.sleeps == [] and lines == [] and len(run.calls) == 1


def test_a_rate_limit_whose_read_failed_and_header_is_over_the_bound_gives_up_with_no_reset():
    clock = _Clock()
    run = _script(
        _http_failed(403, [("Retry-After", "120")], RATE_LIMITED), _failed(RATE_LIMITED), "never"
    )
    call, lines = _accessing(run, clock, cap=60)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert "GitHub asked to wait 120 s, over the 60 s bound" in str(raised.value)
    assert raised.value.resets_at is None and clock.sleeps == [] and lines == []


def test_a_rate_limit_whose_read_failed_and_headers_are_unreadable_runs_out_with_no_reset():
    clock = _Clock()
    failure = _failed(RATE_LIMITED)
    run = _script(failure, _failed(RATE_LIMITED), failure, _failed(RATE_LIMITED), failure)
    call, _ = _accessing(run, clock)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at is None and sum(clock.sleeps) == 2 + 8


def test_a_timeout_uses_the_backoff_even_with_access():
    clock = _Clock()
    run = _script(subprocess.TimeoutExpired(["gh"], 60), "done")
    call, _ = _accessing(run, clock, read=True)
    assert call() == "done" and sum(clock.sleeps) == 2


def test_the_nested_rate_limit_read_runs_with_access_none(monkeypatch):
    seen: list[GithubAccess | None] = []
    real = run_module.run_gh

    def spy(*args, **kwargs):
        seen.append(kwargs.get("access", "absent"))
        return real(*args, **kwargs)

    monkeypatch.setattr(run_module, "run_gh", spy)
    clock = _Clock(1_000)
    run = _script(_http_failed(403, [], RATE_LIMITED), _reset_json(1_001), "done")
    call, _ = _accessing(
        run, clock, access=GithubAccess(gate=StubGate(), cache=object(), budget=object())
    )
    assert call() == "done"
    assert seen == [None]


def _plain(stderr, code=1, stdout="not http"):
    return subprocess.CalledProcessError(code, ["gh"], output=stdout, stderr=stderr)


UNREACHABLE = "error connecting to api.github.com"
_PARITY = {
    "success": (lambda: ["ok"], False),
    "transient": (lambda: [_plain(BAD_GATEWAY), "ok"], False),
    "transient exhausted": (lambda: [_plain(BAD_GATEWAY)] * 3, False),
    "transient with no stdout": (lambda: [_plain(BAD_GATEWAY, stdout=None), "ok"], False),
    "rate limited, reset read": (
        lambda: [_plain(RATE_LIMITED), _reset_json(1_030), "ok"],
        False,
    ),
    "rate limited, reset not read": (
        lambda: [_plain(RATE_LIMITED), _failed(RATE_LIMITED), "ok"],
        False,
    ),
    "rate limited exhausted": (
        lambda: [_plain(RATE_LIMITED), _reset_json(1_010)] * 2 + [_plain(RATE_LIMITED)],
        False,
    ),
    "rate limited with no stdout": (
        lambda: [_plain(RATE_LIMITED, stdout=None), _failed(RATE_LIMITED), "ok"],
        False,
    ),
    "timeout retried": (lambda: [subprocess.TimeoutExpired(["gh"], 60), "ok"], True),
    "timeout not retried": (lambda: [subprocess.TimeoutExpired(["gh"], 60)], False),
    "unreachable": (lambda: [_plain(UNREACHABLE)] * 3, False),
    "auth exit 4": (lambda: [_plain(UNREACHABLE, code=4)], False),
    "plain refusal": (lambda: [_plain("gh: Not Found (HTTP 404)")], False),
}


def _observed(outcomes, read, access):
    """Everything an outside observer sees of one `run_gh` call under a policy."""
    queue = list(outcomes)
    calls: list[tuple[list[str], dict]] = []

    def run(argv, **kwargs):
        calls.append(
            (list(argv), {k: kwargs[k] for k in ("cwd", "capture_output", "text", "check")})
        )
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(argv, 0, stdout=outcome, stderr="")

    clock = _Clock(1_000)
    lines: list[str] = []
    try:
        result: object = run_gh(
            run,
            ("api", "/x"),
            cwd=Path("."),
            not_installed="no gh",
            latch=None,
            failed=lambda stderr: f"failed: {stderr}",
            log=lines.append,
            retry=_policy(clock),
            retry_timeouts=read,
            access=access,
        )
    except Exception as exc:
        result = (
            type(exc),
            str(exc),
            getattr(exc, "status", None),
            getattr(exc, "resets_at", None),
        )
    return calls, lines, clock.sleeps, result


@pytest.mark.parametrize("case", list(_PARITY))
def test_access_on_stdout_that_is_not_http_changes_nothing(case):
    outcomes, read = _PARITY[case]
    assert _observed(outcomes(), read, None) == _observed(outcomes(), read, GithubAccess())


# --- the write turn (GH-1107, ADR-0107) ---------------------------------------------------


class _FakeGate:
    """A `WriteGate` that plays a scripted list of turns and records what each `take` got.
    Its `take` moves the shared clock by the turn's wait, as a real gate's sleep would."""

    def __init__(self, turns, cap_s=30.0, clock=None):
        self._cap_s = cap_s
        self.turns = list(turns)
        self.remaining: list[float] = []
        self.clock = clock

    @property
    def cap_s(self) -> float:
        return self._cap_s

    def take(self, remaining_s: float) -> Turn:
        self.remaining.append(remaining_s)
        turn = self.turns.pop(0) if self.turns else Turn("granted", 0.0)
        if self.clock is not None:
            self.clock.t += turn.waited_s
        return turn


def _gated(run, gate, *, args=("issue", "comment", "7"), write=None, cap=900, clock=None):
    clock = _Clock() if clock is None else clock
    lines: list[str] = []
    writer: WriteGate = gate
    call = lambda: run_gh(  # noqa: E731
        run,
        args,
        cwd=Path("."),
        not_installed="no gh",
        latch=None,
        failed=lambda stderr: f"failed: {stderr}",
        log=lines.append,
        retry=_policy(clock, cap=cap),
        access=GithubAccess(gate=writer),
        write=write,
    )
    return call, lines, clock


def test_a_write_takes_a_turn_and_a_read_does_not():
    gate = _FakeGate([])
    call, _, _ = _gated(_script("ok"), gate)
    assert call() == "ok" and gate.remaining == [30.0]
    gate = _FakeGate([])
    call, _, _ = _gated(_script("ok"), gate, args=("issue", "view", "7"))
    assert call() == "ok" and gate.remaining == []


def test_write_overrides_is_write_in_both_directions():
    gate = _FakeGate([])
    call, _, _ = _gated(_script("ok"), gate, args=("issue", "view", "7"), write=True)
    call()
    assert gate.remaining == [30.0]
    gate = _FakeGate([])
    call, _, _ = _gated(_script("ok"), gate, write=False)
    call()
    assert gate.remaining == []


def test_a_retry_takes_a_new_turn_on_the_second_attempt():
    gate = _FakeGate([])
    run = _script(_failed(BAD_GATEWAY), "ok")
    call, _, clock = _gated(run, gate)
    assert call() == "ok"
    assert gate.remaining == [30.0, 28.0] and len(run.calls) == 2 and sum(clock.sleeps) == 2


@pytest.mark.parametrize("outcome", ["refused", "stopped"])
def test_a_refused_or_stopped_turn_raises_without_calling_run(outcome):
    gate = _FakeGate([Turn(outcome, 0.0)])
    run = _script("never")
    call, _, _ = _gated(run, gate)
    with pytest.raises(TrackerTurnRefused) as raised:
        call()
    assert isinstance(raised.value, TrackerTransient)
    assert run.calls == [] and raised.value.status is None


def test_the_turn_log_lines_are_exact_and_a_zero_wait_logs_nothing():
    call, lines, _ = _gated(_script("ok"), _FakeGate([Turn("granted", 0.0)]))
    call()
    assert lines == []
    call, lines, _ = _gated(_script("ok"), _FakeGate([Turn("granted", 2.5)]))
    call()
    assert lines == ["agentic: gh issue comment waiting 2.5 s for its write turn"]
    call, lines, _ = _gated(_script("never"), _FakeGate([Turn("refused", 0.0)], cap_s=30))
    with pytest.raises(TrackerTurnRefused) as refused:
        call()
    assert lines == ["agentic: gh issue comment write turn refused: over the 30 s bound"]
    assert str(refused.value) == "gh issue comment write turn refused: over the 30 s bound"
    call, lines, _ = _gated(_script("never"), _FakeGate([Turn("stopped", 1.0)]))
    with pytest.raises(TrackerTurnRefused):
        call()
    assert lines == ["agentic: gh issue comment write turn refused: the wait was stopped"]


def test_one_calls_turn_waits_and_sleeps_stay_within_the_cap():
    clock = _Clock()
    gate = _FakeGate([Turn("granted", 10.0), Turn("granted", 3.0)], cap_s=30, clock=clock)
    run = _script(_failed(BAD_GATEWAY), "ok")
    call, _, _ = _gated(run, gate, clock=clock)
    assert call() == "ok"
    assert gate.remaining == [30.0, 18.0]  # 30, then 30 - 10 - 2
    assert 10 + sum(clock.sleeps) + 3 <= gate.cap_s


def test_a_backoff_over_the_remaining_time_raises_the_kinds_error_without_sleeping():
    clock = _Clock()
    gate = _FakeGate([Turn("granted", 25.0)], cap_s=30, clock=clock)
    run = _script(_failed(BAD_GATEWAY), _failed(BAD_GATEWAY), "never")
    # Attempt 1 waits 2 s; attempt 2 would wait 8 s with 30 - 25 - 2 = 3 s left.
    call, lines, _ = _gated(run, gate, clock=clock)
    with pytest.raises(TrackerTransient) as raised:
        call()
    assert str(raised.value) == (
        "gh issue comment met a transient GitHub error; its wait is 8 s, "
        "over the 3 s left of its 30 s write bound (HTTP 502)"
    )
    assert raised.value.status == 502 and not isinstance(raised.value, TrackerTurnRefused)
    assert clock.sleeps == [1, 1] and len(run.calls) == 2
    assert not any("retrying in 8" in line for line in lines)


def test_a_backoff_with_nothing_left_refuses_before_any_sleep():
    clock = _Clock()
    gate = _FakeGate([Turn("granted", 30.0)], cap_s=30, clock=clock)
    run = _script(_failed(BAD_GATEWAY), "never")
    call, lines, _ = _gated(run, gate, clock=clock)
    with pytest.raises(TrackerTransient) as raised:
        call()
    assert "over the 0 s left of its 30 s write bound" in str(raised.value)
    assert clock.sleeps == [] and len(run.calls) == 1
    assert not any("retrying" in line for line in lines)


def test_a_rate_limit_over_the_remaining_time_carries_the_reset_it_read():
    clock = _Clock(1_000)
    gate = _FakeGate([], cap_s=30, clock=clock)
    run = _script(_failed(RATE_LIMITED), _reset_json(1_100), "never")
    call, lines, _ = _gated(run, gate, clock=clock)
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at == datetime.fromtimestamp(1_100, UTC)
    assert "its wait is 100 s, over the 30 s left of its 30 s write bound" in str(raised.value)
    assert clock.sleeps == [] and len(run.calls) == 2
    assert not any("retrying" in line for line in lines)


def test_the_rate_limit_read_never_takes_a_turn():
    clock = _Clock(1_000)
    gate = _FakeGate([], cap_s=30, clock=clock)
    run = _script(_failed(RATE_LIMITED), _reset_json(1_005), "ok")
    call, _, _ = _gated(run, gate, clock=clock)
    assert call() == "ok"
    assert len(gate.remaining) == 2 and len(run.calls) == 3  # the read is the middle call


def _observed_turnless(outcomes, read, access):
    queue = list(outcomes)
    calls: list[tuple[list[str], dict]] = []

    def run(argv, **kwargs):
        calls.append((list(argv), dict(kwargs)))
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(argv, 0, stdout=outcome, stderr="")

    clock = _Clock(1_000)
    lines: list[str] = []
    try:
        result: object = run_gh(
            run,
            ("issue", "comment", "7"),
            cwd=Path("."),
            not_installed="no gh",
            latch=None,
            failed=lambda stderr: f"failed: {stderr}",
            log=lines.append,
            retry=_policy(clock),
            retry_timeouts=read,
            access=access,
        )
    except Exception as exc:
        result = (
            type(exc),
            str(exc),
            getattr(exc, "status", None),
            getattr(exc, "resets_at", None),
        )
    return calls, lines, clock.sleeps, result


_TURNLESS = {
    "success": (lambda: ["ok"], False),
    "refusal": (lambda: [_plain("gh: Not Found (HTTP 404)")], False),
    "timeout": (lambda: [subprocess.TimeoutExpired(["gh"], 60)], False),
    "exhausted retry": (lambda: [_plain(BAD_GATEWAY)] * 3, False),
}


@pytest.mark.parametrize("case", list(_TURNLESS))
def test_without_a_gate_a_write_is_the_same_as_without_access(case):
    outcomes, read = _TURNLESS[case]
    assert _observed_turnless(outcomes(), read, None) == _observed_turnless(
        outcomes(), read, GithubAccess()
    )


# --- the `call` label (GH-1089) --------------------------------------------------------


def _labelled(run, args, *, call, retry=None, retry_timeouts=False, access=None):
    lines: list[str] = []
    runner = lambda: run_gh(  # noqa: E731
        run,
        args,
        cwd=Path("."),
        not_installed="no gh",
        latch=None,
        failed=lambda stderr: f"failed: {stderr}",
        log=lines.append,
        retry=retry,
        retry_timeouts=retry_timeouts,
        access=access,
        call=call,
    )
    return runner, lines


_API_ARGS = ("api", "-i", "-X", "POST", "repos/{owner}/{repo}/pulls", "-f", "title=t")


def test_a_call_label_names_the_timeout_and_the_unreachable_message_and_line():
    runner, lines = _labelled(
        _raising(subprocess.TimeoutExpired(["gh"], 60)), _API_ARGS, call="pr create"
    )
    with pytest.raises(TrackerTimedOut) as timed_out:
        runner()
    assert str(timed_out.value) == "gh pr create timed out after 60 s"
    assert lines == [
        "agentic: gh pr create timed out after 60 s; this read fails and the next round retries"
    ]
    runner, lines = _labelled(
        _raising(_failed("error connecting to api.github.com")), _API_ARGS, call="pr create"
    )
    with pytest.raises(TrackerUnreachable) as unreachable:
        runner()
    assert str(unreachable.value) == "gh pr create could not reach GitHub (error connecting to)"
    assert lines == [
        "agentic: gh pr create could not reach GitHub (error connecting to); "
        "this read fails and the next round retries"
    ]


def test_a_call_label_names_the_retry_lines_and_the_exhaustion_message():
    clock = _Clock()
    run = _script(*[_failed(BAD_GATEWAY)] * 3)
    runner, lines = _labelled(run, _API_ARGS, call="issue comment", retry=_policy(clock))
    with pytest.raises(TrackerTransient) as raised:
        runner()
    assert str(raised.value).startswith("gh issue comment met a transient GitHub error on each of")
    assert all(line.startswith("agentic: gh issue comment ") for line in lines)


def test_a_call_label_names_the_write_turn_lines():
    call, lines = _labelled(
        _script("ok"),
        _API_ARGS,
        call="pr create",
        access=GithubAccess(gate=_FakeGate([Turn("granted", 2.5)])),
    )
    call()
    assert lines == ["agentic: gh pr create waiting 2.5 s for its write turn"]


def test_a_call_label_does_not_change_how_the_failure_text_is_built():
    runner, _ = _labelled(_raising(_failed("boom")), _API_ARGS, call="pr create")
    with pytest.raises(ValueError, match="^failed: boom$"):
        runner()


def test_without_a_call_label_the_wording_is_the_first_two_arguments():
    runner, lines = _labelled(_raising(subprocess.TimeoutExpired(["gh"], 60)), _API_ARGS, call=None)
    with pytest.raises(TrackerTimedOut, match="^gh api -i timed out after 60 s$"):
        runner()
    assert lines == [
        "agentic: gh api -i timed out after 60 s; this read fails and the next round retries"
    ]


# --- the GraphQL rate-limit message (GH-1214) -------------------------------------------

GRAPHQL_RATE_LIMITED = "GraphQL: API rate limit already exceeded for user ID 123."


@pytest.mark.parametrize(
    "stderr", [RATE_LIMITED, GRAPHQL_RATE_LIMITED, GRAPHQL_RATE_LIMITED.upper()]
)
def test_both_rate_limit_messages_classify_as_rate_limited(stderr):
    from agentic.core.process.adapters.github.run import _retryable_kind

    assert _retryable_kind(1, stderr) == "rate_limited"


def test_an_unrelated_message_is_not_rate_limited():
    from agentic.core.process.adapters.github.run import _retryable_kind

    assert _retryable_kind(1, "GraphQL: Could not resolve to a Repository") is None


def test_the_graphql_message_waits_for_the_graphql_reset_alone():
    from datetime import UTC, datetime

    from agentic.core.process.application.ports import TrackerRateLimited

    clock = _Clock(1_000)
    only_graphql = json.dumps(
        {
            "resources": {
                "core": {"remaining": 4_000, "reset": 1_050},
                "graphql": {"remaining": 0, "reset": 1_200},
            }
        }
    )
    run = _script(_failed(GRAPHQL_RATE_LIMITED), only_graphql)
    call, _ = _retrying(run, clock, cap=60, args=("issue", "list"))
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at == datetime.fromtimestamp(1_200, UTC)


def test_the_graphql_message_with_no_resource_at_zero_ends_with_no_reset():
    from agentic.core.process.application.ports import TrackerRateLimited

    clock = _Clock(1_000)
    spent_nowhere = json.dumps({"resources": {"graphql": {"remaining": 9, "reset": 1_200}}})
    run = _script(
        *[_failed(GRAPHQL_RATE_LIMITED), spent_nowhere] * 2, _failed(GRAPHQL_RATE_LIMITED)
    )
    call, _ = _retrying(run, clock, args=("issue", "list"))
    with pytest.raises(TrackerRateLimited) as raised:
        call()
    assert raised.value.resets_at is None


# --- the header refresh of the budget (GH-1085) -------------------------------------------

CAPTURES = Path(__file__).parents[2] / "domain" / "fixtures" / "github_access"
RESET = 1795440009
SEED_AT = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
TOKEN = "ghp_REFRESH0123456789abcdefghijklmnopq"
GH_API = ("api", "-i", "/x")


def _capture(name):
    return (CAPTURES / f"{name}.http").read_bytes().decode()


def _seed(directory):
    """A store holding core and graphql at the capture's reset with a higher remaining."""
    reset = datetime.fromtimestamp(RESET, tz=UTC)
    store = FilesystemBudgetStore(directory)
    keys = AccountKeys(
        bounded_run, Path("."), {"GH_TOKEN": TOKEN}, lambda: SEED_AT, calls=InProcessGhCallLog()
    )
    account = keys.key()
    assert account is not None
    seeded = Budget(
        {
            "core": ResourceBudget(4990, reset),
            "graphql": ResourceBudget(100, reset),
            "search": None,
        },
        SEED_AT,
    )
    store.put(account, SEED_AT, seeded)
    budget = AccountBudget(store, keys, bounded_run, Path("."), lambda: SEED_AT)
    return store, account, budget, seeded


def _outcome(run, args, access, retry=None):
    try:
        return (
            "ok",
            run_gh(
                run,
                args,
                cwd=Path("."),
                not_installed="no gh",
                latch=None,
                failed=lambda stderr: f"failed: {stderr}",
                log=lambda line: None,
                retry=retry,
                access=access,
            ),
        )
    except Exception as exc:
        return ("raised", type(exc), str(exc), getattr(exc, "resets_at", None))


def _run_of(stdout, returncode=0, stderr=""):
    def run(argv, **kwargs):
        if "rate_limit" in argv:
            document = {"resources": {"core": {"remaining": 0, "reset": RESET}}}
            return subprocess.CompletedProcess(argv, 0, json.dumps(document), "")
        if returncode:
            raise subprocess.CalledProcessError(returncode, argv, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    return run


def _no_wait_retry():
    return GhRetry(max_wait_s=1, now=lambda: 0.0, sleep=lambda seconds: None)


_LIMITED = "gh: API rate limit exceeded (HTTP 403)"
_REFRESH = [
    pytest.param("ok_200", 0, "", None, 4930, id="ok_200"),
    pytest.param("not_modified_304", 0, "", None, 4930, id="not_modified_304"),
    pytest.param("not_found_404", 1, "gh: Not Found (HTTP 404)", None, 4929, id="not_found_404"),
    pytest.param("bad_gateway_502", 1, "gh: HTTP 502", None, 4930, id="bad_gateway_502"),
    pytest.param("rate_limited_403", 1, _LIMITED, None, 0, id="rate_limited_403"),
    pytest.param("rate_limited_403", 1, _LIMITED, "retry", 0, id="rate_limited_403_retry"),
    pytest.param("bad_gateway_502", 1, "gh: HTTP 502", "retry", 4930, id="bad_gateway_502_retry"),
]


@pytest.mark.parametrize(("name", "code", "stderr", "policy", "remaining"), _REFRESH)
def test_a_captured_response_refreshes_its_resource_and_changes_nothing_else(
    tmp_path, name, code, stderr, policy, remaining
):
    store, account, budget, seeded = _seed(tmp_path)
    retry = _no_wait_retry() if policy else None
    run = _run_of(_capture(name), code, stderr)
    # With a policy, an access with no budget is the baseline: `access=None` would not read the
    # headers' wait (GH-1091), which is not what the budget changes.
    without = _outcome(run, GH_API, GithubAccess() if retry else None, retry)
    assert store.load(account) == seeded  # no budget, nothing touched
    with_budget = _outcome(run, GH_API, GithubAccess(budget=budget), retry)
    assert with_budget == without
    after = store.load(account)
    assert after is not None
    assert after.resources["core"].remaining == remaining
    assert after.resources["core"].reset == seeded.resources["core"].reset
    assert after.resources["graphql"] == seeded.resources["graphql"]
    assert after.resources["search"] is None
    assert after.fetched_at == seeded.fetched_at
    if name == "rate_limited_403" and retry is not None:
        assert with_budget[1] is TrackerRateLimited
        assert with_budget[3] == datetime.fromtimestamp(RESET, tz=UTC)


def test_a_repeated_header_response_is_the_same_string_and_the_store_stays_valid(tmp_path):
    store, account, budget, seeded = _seed(tmp_path)
    run = _run_of(_capture("repeated_header_200"))
    without = _outcome(run, GH_API, None)
    assert _outcome(run, GH_API, GithubAccess(budget=budget)) == without
    assert store.load(account) is not None


def test_paginate_observes_the_first_block_only(tmp_path):
    store, account, budget, seeded = _seed(tmp_path)
    first = _capture("ok_200")
    second = first.replace("X-Ratelimit-Remaining: 4930", "X-Ratelimit-Remaining: 4000")
    run = _run_of(first + second)
    args = ("api", "--paginate", "-i", "/x")
    assert _outcome(run, args, GithubAccess(budget=budget)) == _outcome(run, args, None)
    after = store.load(account)
    assert after is not None
    assert after.resources["core"].remaining == 4930


class _Spy:
    def __init__(self):
        self.seen = []

    def observed(self, headers):
        self.seen.append(dict(headers))


@pytest.mark.parametrize("stdout", [None, b"HTTP/2.0 403 Forbidden\r\n\r\n"])
def test_a_failed_call_whose_stdout_is_not_text_observes_nothing(stdout):
    spy = _Spy()
    run = _run_of(stdout, 1, "gh: HTTP 404")
    assert _outcome(run, GH_API, GithubAccess(budget=spy)) == _outcome(run, GH_API, None)
    assert spy.seen == []


def test_a_call_that_does_not_ask_for_headers_splits_nothing(monkeypatch):
    spy = _Spy()
    calls = []
    monkeypatch.setattr(run_module, "split_response", lambda text: calls.append(text))
    run = _run_of(_capture("ok_200"))
    _outcome(run, ("api", "/x"), GithubAccess(budget=spy))
    _outcome(run, ("issue", "list", "-i"), GithubAccess(budget=spy))
    assert calls == []
    assert spy.seen == []


def test_access_none_makes_no_store_call(tmp_path):
    store, account, budget, seeded = _seed(tmp_path)
    touched = []
    budget._store = type(
        "Spy",
        (),
        {"observe": lambda self, *a: touched.append(a), "load": lambda self, *a: touched.append(a)},
    )()
    _outcome(_run_of(_capture("ok_200")), GH_API, None)
    assert touched == []


def test_an_observer_that_raises_changes_neither_the_string_nor_the_error():
    class Raising:
        def observed(self, headers):
            raise RuntimeError("boom")

    for name, code, stderr in [("ok_200", 0, ""), ("not_found_404", 1, "gh: Not Found (HTTP 404)")]:
        run = _run_of(_capture(name), code, stderr)
        assert _outcome(run, GH_API, GithubAccess(budget=Raising())) == _outcome(run, GH_API, None)


def test_stdout_that_is_not_http_is_swallowed_and_observed_by_nobody():
    spy = _Spy()
    run = _run_of("not http at all")
    assert _outcome(run, GH_API, GithubAccess(budget=spy)) == ("ok", "not http at all")
    assert spy.seen == []
