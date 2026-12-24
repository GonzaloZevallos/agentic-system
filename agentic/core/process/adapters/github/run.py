"""The only place that starts `gh` (GH-266, ADR-0050).

`run_gh` is what the tracker and the inbox call; `bounded_run` is their default `run`: a
`subprocess.run` that cannot wait forever. A `gh` call that stalls (the network, GitHub,
a credential helper nobody answers) used to hold the poller's round, and the registry
lock, for good; now it ends as `TrackerTimedOut` and the next round retries.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import select
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from ...application.ports import (
    GhCallLog,
    StopFlag,
    TrackerCallFailed,
    TrackerRateLimited,
    TrackerRefused,
    TrackerTimedOut,
    TrackerTransient,
    TrackerTurnRefused,
    TrackerUnreachable,
    WriteGate,
)
from ...domain.gh_calls import kind_of
from ...domain.github_access import (
    GithubAccess,
    HttpResponse,
    NotAnHttpResponse,
    includes_headers,
    is_write,
    split_response,
    wait_from,
)
from ...domain.rate_limit_wait import RateLimitReading

# Declared, not measured: a healthy call takes about a second. One constant to change if a
# real incident shows 60 s too long (no Configuration field, like FETCH_TIMEOUT_S).
GH_TIMEOUT_S: float = 60
# How long the wait for a killed `gh` to close its pipes and exit may take.
GH_DRAIN_S: float = 2

# What `gh` prints when it cannot reach GitHub, matched case-insensitively against its
# stderr (GH-290, ADR-0050 addendum). The only module that compares text from `gh` to
# classify. Captured from gh 2.100.0 on exit 1 (`GH_HOST=nonexistent.invalid gh api /`):
# "error connecting to nonexistent.invalid\ncheck your internet connection or
# https://githubstatus.com". A marker is added only with a stderr captured from the pinned
# `gh`: a missing one costs a poller restart, an extra one hides a real error.
GH_UNREACHABLE_MARKERS: tuple[str, ...] = ("error connecting to",)
# What `gh` prints when GitHub answered with a gateway error (GH-389), matched
# case-insensitively against its stderr. Captured from gh 2.100.0 on exit 1 in the GH-374 run
# (`.agentic/logs/GH-374-20261027T143450Z.log`, `gh issue comment`): "non-200 OK status code:
# 502 Bad Gateway body: ...". Since GH-438 the status classifier below (`http_status`) decides
# the retry; this marker stays as the 502 evidence the GH-389 tests pin. "connection reset by
# peer" and "secondary rate limit" are NOT here: no line of the pinned `gh`'s source or
# captured stderr is cited for them, and an unrecognised stderr stays an immediate failure.
GH_TRANSIENT_MARKERS: tuple[str, ...] = ("non-200 ok status code: 502",)
# The HTTP status `gh` prints (GH-438), read by `http_status` and nothing else: the one place
# that compares text from `gh` to classify. Four forms, each with its evidence.
#   (a) The pinned gh's source, `pkg/cmd/api/api.go`: `serverError = fmt.Sprintf("HTTP %d",
#       resp.StatusCode)` is the whole error line, printed as "gh: HTTP 502"; with a message
#       from the response body it is "gh: <message> (HTTP %d)".
#   (b) Captured from gh 2.100.0 on exit 1 (`gh api /repos/<owner>/<repo>/issues/0`):
#       "gh: Not Found (HTTP 404)".
#   (c) The GH-374 stderr cited above: "non-200 OK status code: 502 Bad Gateway body: ...".
#       Its source (GH-1517): cli/shurcooL-graphql v0.0.4, `graphql.go`, which the mutation of
#       `gh pr merge` goes through.
#   (d) The bare form (GH-1517), read in the source and not captured: go-gh v2.16.0 (the one
#       gh 2.100.0 builds with), `pkg/api/errors.go`, `HTTPError.Error()` formats
#       "HTTP %d: %s (%s)" (status, message, URL) or "HTTP %d (%s)" with no message, and gh
#       2.100.0 `internal/ghcmd/cmd.go`, `printError`, writes it with no prefix. It is what
#       `gh repo view` and the GraphQL reads of `gh pr merge` print. Read only at the start of
#       a line: elsewhere "HTTP n" may be a message quoting a status.
# Exactly three digits, so "(HTTP 4040)" or a stray number is no status.
_HTTP_STATUS = re.compile(
    r"(?:\bgh: HTTP |\(HTTP |non-200 OK status code: |^HTTP (?=\d{3}(?::| \(http)))(\d{3})(?!\d)",
    re.IGNORECASE | re.MULTILINE,
)
# The statuses that are the server failing, not an answer to the question: retried under a
# policy (GH-438), which reads and repeatable writes have and `_gh` calls do not. 503 and 504
# are backed by the pinned source's `HTTP %d` form, not by a captured failure; if `gh`'s
# wording changes the classifier does not retry, the safe side. 500 (GH-1517) is a server
# failure, not an answer about the request; it is backed by the source's forms (a) and (d)
# above, not by a captured failure.
GH_TRANSIENT_STATUSES: frozenset[int] = frozenset({500, 502, 503, 504})
# What `gh` prints when the primary rate limit is spent ("API rate limit exceeded ... (HTTP
# 403)") or when a GraphQL call hits it ("GraphQL: API rate limit already exceeded ..."); the
# wait for it comes from `gh api rate_limit`, never from this text. Used only in this module.
GH_RATE_LIMIT_MARKERS: tuple[str, ...] = (
    "api rate limit exceeded",
    "api rate limit already exceeded",
)
# The longest one retry wait or rate-limit wait may be: for `run`/`resume`, and for the
# `merge`/`land` children, which must not hold the lane of the runs exempt from the cap for
# more than a minute (GH-389, ADR-0050 addendum).
GH_RATE_WAIT_MAX_S: float = 900
GH_EXEMPT_WAIT_MAX_S: float = 60
# A wait sleeps in slices of at most this long, checking the `StopFlag` between them.
_SLICE_S: float = 1
# `gh`'s exit code for an authentication failure: never a connectivity failure.
GH_EXIT_AUTH = 4

Run = Callable[..., subprocess.CompletedProcess[str]]


class RateLimitLatch:
    """A fact that crosses threads and must be read exactly once: a call or board request
    ended rate-limited. `mark` sets it; `take` returns it and clears it in one step."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._marked = False

    def mark(self) -> None:
        with self._lock:
            self._marked = True

    def take(self) -> bool:
        with self._lock:
            marked, self._marked = self._marked, False
            return marked


def graphql_rate_limited(errors: Iterable[object]) -> bool:
    """Whether any error of a GraphQL response carries the `RATE_LIMITED` code: GitHub answers
    it as HTTP 200, so no `gh` text says it."""
    for error in errors:
        if not isinstance(error, dict):
            continue
        extensions = error.get("extensions")
        code = extensions.get("code") if isinstance(extensions, dict) else None
        if error.get("type") == "RATE_LIMITED" or code == "RATE_LIMITED":
            return True
    return False


def print_line(line: str) -> None:
    """The default `log`: stdout, flushed, the stream the poller's round lines use, so a
    `--detach` log file gets it too."""
    print(line, flush=True)


def _kill_group(proc: subprocess.Popen[str]) -> None:
    # `start_new_session` made the child its own group leader: `gh` and whatever it
    # started (a credential helper, a pager) die together.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)


def bounded_run(
    args: Sequence[str],
    *,
    cwd: Path | str | None,
    capture_output: bool = True,
    text: bool = True,
    check: bool = False,
    timeout_s: float = GH_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    """`subprocess.run` that gives up after `timeout_s` seconds by raising the
    `TimeoutExpired` of that wait, having killed the child's whole process group first.
    Writes nothing: the line belongs to `run_gh`. Its own session and no stdin, so a
    prompt never waits on a terminal nobody is at."""
    pipe = subprocess.PIPE if capture_output else None
    proc = subprocess.Popen(
        args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=pipe,
        stderr=pipe,
        text=text,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as expired:
        _kill_group(proc)
        try:
            expired.output, expired.stderr = proc.communicate(timeout=GH_DRAIN_S)
        except subprocess.TimeoutExpired:
            # Something that left the group still holds the pipes: stop reading them.
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=GH_DRAIN_S)
        raise expired from None
    except BaseException:
        _kill_group(proc)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=GH_DRAIN_S)
        raise
    returncode = proc.returncode
    if check and returncode:
        raise subprocess.CalledProcessError(returncode, args, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


@dataclass(frozen=True)
class StreamRead:
    """What `bounded_stream` read: at most `max_bytes` of stdout in `data`, `truncated` bytes
    past that counted and dropped, the exit code (-1 when the child was still running and was
    killed) and whether the wait ended at the timeout."""

    data: bytes
    truncated: int
    returncode: int
    timed_out: bool


def bounded_stream(
    args: Sequence[str],
    *,
    cwd: Path | str | None,
    max_bytes: int,
    timeout_s: float,
    tail: bool = False,
) -> StreamRead:
    """Runs `args` and reads its stdout as a stream (GH-449): keeps the first `max_bytes`,
    counts and discards the rest, gives up at `timeout_s` seconds having killed the child's
    process group. Memory is bounded by `max_bytes`, whatever the child prints. stderr is
    never read; no stdin.

    With `tail` (GH-464) it keeps the LAST `max_bytes` instead: a ring buffer that drops the
    oldest bytes before each chunk is added, so it never holds more than `max_bytes`, and
    `truncated` counts what was dropped from the head."""
    proc = subprocess.Popen(
        args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    assert proc.stdout is not None  # stdout=PIPE
    fd = proc.stdout.fileno()
    deadline = time.monotonic() + timeout_s
    kept = bytearray()
    dropped = 0
    timed_out = False
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                timed_out = True
                break
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            if tail:
                old = min(len(kept), max(len(kept) + len(chunk) - max_bytes, 0))
                del kept[:old]
                kept += chunk[len(chunk) - min(len(chunk), max_bytes) :]
                dropped += old + max(len(chunk) - max_bytes, 0)
                continue
            room = max_bytes - len(kept)
            kept += chunk[:room]
            dropped += max(len(chunk) - room, 0)
        if timed_out:
            _kill_group(proc)
    finally:
        proc.stdout.close()
        try:
            proc.wait(timeout=GH_DRAIN_S)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
    return StreamRead(
        bytes(kept), dropped, -1 if proc.returncode is None else proc.returncode, timed_out
    )


def http_status(stderr: str) -> int | None:
    """The HTTP status `gh` printed in `stderr`, in one of the forms `_HTTP_STATUS` cites;
    `None` for any other text."""
    found = _HTTP_STATUS.search(stderr)
    return None if found is None else int(found.group(1))


def _with_status(message: str, status: int | None) -> str:
    return message if status is None else f"{message} (HTTP {status})"


def _unreachable_marker(returncode: int, stderr: str) -> str | None:
    if returncode == GH_EXIT_AUTH:
        return None
    lowered = stderr.lower()
    return next((marker for marker in GH_UNREACHABLE_MARKERS if marker in lowered), None)


@dataclass(frozen=True)
class GhRetry:
    """The opt-in policy of a process that owns a task (GH-389, ADR-0050 addendum): up to
    `attempts` calls in all, `backoff_s[n]` seconds before call n + 2, no single wait longer
    than `max_wait_s`. `sleep` and `now` are injected so a test never waits for real; the
    wait sleeps in slices of at most a second and stops as soon as `stop` is set."""

    max_wait_s: float
    attempts: int = 3
    backoff_s: tuple[float, ...] = (2, 8, 30)
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.time
    stop: StopFlag | None = None

    def wait(self, seconds: float) -> bool:
        """Sleeps `seconds`; `False` when the stop flag ended the wait early."""
        remaining = seconds
        while remaining > 0:
            if self.stop is not None and self.stop.is_set():
                return False
            step = min(_SLICE_S, remaining)
            self.sleep(step)
            remaining -= step
        return True

    def backoff(self, attempt: int) -> float:
        index = min(attempt - 1, len(self.backoff_s) - 1)
        return min(self.backoff_s[index], self.max_wait_s)


_Kind = Literal["timed_out", "unreachable", "transient", "rate_limited"]
_ERRORS: dict[_Kind, type[TrackerCallFailed]] = {
    "timed_out": TrackerTimedOut,
    "unreachable": TrackerUnreachable,
    "transient": TrackerTransient,
    "rate_limited": TrackerRateLimited,
}
_PHRASES: dict[_Kind, str] = {
    "timed_out": "timed out",
    "unreachable": "could not reach GitHub",
    "transient": "met a transient GitHub error",
    "rate_limited": "met the GitHub rate limit",
}


def _retryable_kind(returncode: int, stderr: str) -> _Kind | None:
    """The class of a non-zero exit a retry may change; `None` for anything else,
    authentication failures among them."""
    if returncode == GH_EXIT_AUTH:
        return None
    lowered = stderr.lower()
    if any(marker in lowered for marker in GH_RATE_LIMIT_MARKERS):
        return "rate_limited"
    if http_status(stderr) in GH_TRANSIENT_STATUSES or any(
        marker in lowered for marker in GH_TRANSIENT_MARKERS
    ):
        return "transient"
    if any(marker in lowered for marker in GH_UNREACHABLE_MARKERS):
        return "unreachable"
    return None


def read_rate_limit_document(run: Run, cwd: Path, *, calls: GhCallLog | None) -> object | None:
    """The `gh api rate_limit` document; `None` when `gh` failed, was not found, timed out or
    printed no JSON. The only place that launches `("api", "rate_limit")` and the only
    `json.loads` of its output (GH-1157): it passes `latch=None` and `access=None` explicitly,
    so the read never marks a latch and is never gated, serialized, budgeted or cached,
    whatever the caller's access. No policy: a rate-limited read must not wait on itself. It
    counts as one `api` call in `calls` (GH-990)."""
    try:
        raw = run_gh(
            run,
            ("api", "rate_limit"),
            cwd=cwd,
            not_installed="gh is not installed",
            failed=lambda stderr: "gh api rate_limit failed",
            log=lambda line: None,
            latch=None,
            access=None,
            calls=calls,
        )
        document: object = json.loads(raw)
    except ValueError:
        return None
    return document


def parse_rate_limit(document: object) -> RateLimitReading | None:
    """The reading of a `gh api rate_limit` document. Pure, no policy: a document or a
    resource that is not what `gh` prints (a missing `remaining` or `reset`, a value that is
    not a number) makes the whole reading `None`, never a partial one."""
    if not isinstance(document, dict):
        return None
    resources = document.get("resources")
    if not isinstance(resources, dict):
        return None
    parsed: dict[str, tuple[int, float]] = {}
    for name, resource in resources.items():
        if not isinstance(name, str) or not isinstance(resource, dict):
            return None
        remaining = resource.get("remaining")
        reset = resource.get("reset")
        if isinstance(remaining, bool) or not isinstance(remaining, int):
            return None
        if isinstance(reset, bool) or not isinstance(reset, int | float):
            return None
        parsed[name] = (remaining, float(reset))
    return RateLimitReading(parsed)


def _rate_limit_reset(run: Run, cwd: Path, calls: GhCallLog | None = None) -> float | None:
    """The largest `reset` (epoch seconds) among the resources `gh api rate_limit` says are
    spent; `None` when the read fails or none is. The read is `read_rate_limit_document`'s:
    it decides the wait, so it is never gated and counts as one `api` call in `calls`."""
    reading = parse_rate_limit(read_rate_limit_document(run, cwd, calls=calls))
    if reading is None:
        return None
    resets = [reset for remaining, reset in reading.resources.values() if remaining == 0]
    return max(resets) if resets else None


def _response_of(exc: subprocess.CalledProcessError) -> HttpResponse | None:
    """The HTTP response `gh api -i` printed on a failed call; `None` when stdout is not text
    or has no headers. Never raises: the one exception caught is `NotAnHttpResponse`."""
    if not isinstance(exc.stdout, str):
        return None
    try:
        return split_response(exc.stdout)
    except NotAnHttpResponse:
        return None


def _observe(access: GithubAccess | None, args: Sequence[str], stdout: object) -> None:
    """Hands the headers of a `gh api -i` response to `access.budget`. Acts only with an
    access that has a budget, a text stdout and an `-i` call (`includes_headers`); anything
    else, `NotAnHttpResponse` and every error of the observer included, is swallowed, so it
    never changes what `run_gh` returns or raises. With `--paginate` only the first page's
    headers are observed, so the stored budget may sit above the real one, never below it."""
    if access is None or access.budget is None or not isinstance(stdout, str):
        return
    if not includes_headers(args):
        return
    try:
        response = split_response(stdout)
        access.budget.observed(dict(response.headers))
    except Exception:
        return


@dataclass(frozen=True)
class _Wait:
    """What `_retry_wait` decided: `seconds` to sleep, or `giving_up` (the reason) instead,
    and the `reset` (epoch seconds) `gh api rate_limit` stated on this call, `None` when none."""

    seconds: float
    giving_up: str | None
    reset: float | None


def _retry_wait(
    kind: _Kind,
    attempt: int,
    retry: GhRetry,
    run: Run,
    cwd: Path,
    call: str,
    response: HttpResponse | None,
    calls: GhCallLog | None = None,
) -> _Wait:
    """Seconds to wait before the next attempt, or the reason to give up instead, and the
    reset read on this call. The only place that decides to wait or to give up. `response` is
    what the failed call printed as HTTP headers (`None` without `access` or without headers):
    a transient error waits as `wait_from` says; a rate limit reads `gh api rate_limit` first
    and falls to `wait_from` only when that read gave nothing, never setting a reset."""
    if attempt >= retry.attempts:
        return _Wait(0, f"gh {call} {_PHRASES[kind]} on each of {retry.attempts} attempts", None)
    reset: float | None = None
    if kind in ("timed_out", "unreachable"):
        return _Wait(retry.backoff(attempt), None, None)
    if kind == "rate_limited":
        reset = _rate_limit_reset(run, cwd, calls)
        if reset is not None:
            seconds = max(reset - retry.now(), 0)
            if seconds > retry.max_wait_s:
                return _Wait(
                    0,
                    (
                        f"gh {call} {_PHRASES[kind]}; its reset is {seconds:g} s away, "
                        f"over the {retry.max_wait_s:g} s bound"
                    ),
                    reset,
                )
            return _Wait(seconds, None, reset)
    if response is None:
        return _Wait(retry.backoff(attempt), None, reset)
    seconds = wait_from(response, retry.now(), retry.backoff(attempt))
    if seconds > retry.max_wait_s:
        return _Wait(
            0,
            (
                f"gh {call} {_PHRASES[kind]}; GitHub asked to wait {seconds:g} s, "
                f"over the {retry.max_wait_s:g} s bound"
            ),
            None,
        )
    return _Wait(seconds, None, None)


def _take_turn(gate: WriteGate, call: str, remaining: float, log: Callable[[str], None]) -> float:
    """One write turn for `call`: the seconds it waited when granted. A refused or stopped turn
    writes one line and raises `TrackerTurnRefused`; `gh` is never launched. No line holds
    anything `gh` printed."""
    turn = gate.take(remaining)
    if turn.outcome == "granted":
        if turn.waited_s > 0:
            log(f"agentic: gh {call} waiting {turn.waited_s:g} s for its write turn")
        return turn.waited_s
    reason = (
        f"over the {gate.cap_s:g} s bound" if turn.outcome == "refused" else "the wait was stopped"
    )
    message = f"gh {call} write turn refused: {reason}"
    log(f"agentic: {message}")
    raise TrackerTurnRefused(message)


# What stays on a subcommand (GH-1089): `pr merge`, `pr close`, `pr reopen`, `pr edit`,
# `pr view`, `issue close`, `issue create`, `issue edit --add-label/--remove-label`, `issue
# view`, `run list`, `run rerun`, `workflow run` and `label create` print no HTTP headers, so
# they get only the backoff of `run_gh`, never a `retry-after` or `x-ratelimit-reset` wait. The
# writes that went to `gh api -i` (`pr create`, `issue comment`, `issue edit --body-file`) pass
# their subcommand name as `call=`.
def run_gh(
    run: Run,
    args: Sequence[str],
    *,
    cwd: Path,
    not_installed: str,
    failed: Callable[[str], str],
    latch: RateLimitLatch | None,
    log: Callable[[str], None] = print_line,
    retry: GhRetry | None = None,
    retry_timeouts: bool = False,
    access: GithubAccess | None = None,
    write: bool | None = None,
    call: str | None = None,
    calls: GhCallLog | None = None,
) -> str:
    """One `gh <args>` call through `run`, its stdout stripped. Every failure is a
    `ValueError`: `not_installed` when there is no `gh`, `failed(stderr)` when it exits
    non-zero (each caller keeps its own wording; a `TrackerRefused` under a policy),
    `TrackerTimedOut` when `run` raised `TimeoutExpired`, `TrackerUnreachable` when `gh`
    exited saying it could not reach GitHub (`GH_UNREACHABLE_MARKERS`, never exit 4). Each
    of the last two writes exactly one line through `log` that names the call and nothing
    `gh` printed.

    With no `retry` that is all (ADR-0050). With one (GH-389), a server error
    (`GH_TRANSIENT_STATUSES`, 500/502/503/504), an unreachable GitHub, the primary rate limit
    and, when `retry_timeouts` (a read), a timeout are retried up to `retry.attempts` calls:
    the rate limit waits until the reset `gh api rate_limit` states, the rest after the
    backoff. One
    `log` line per wait, none with stderr. What runs out ends as `TrackerTransient`,
    `TrackerUnreachable`, `TrackerTimedOut` or `TrackerRateLimited` (also when the reset is
    over `retry.max_wait_s`, with no sleep, or the stop flag ends the wait).

    A `TrackerRateLimited` carries `resets_at` (GH-1031), the aware UTC instant of a reset
    read from `gh api rate_limit`, never from stderr, on exactly two paths: the reset just
    read is over `retry.max_wait_s`, and the attempts ran out (the last reset read). A stopped
    wait, a read that failed and every other kind carry `None`. No extra call is made.

    When `gh` printed an HTTP status (`http_status`), the refusal and the exhaustion message
    end with ` (HTTP nnn)` and the exception carries it as `status` (GH-438); nothing else
    `gh` printed is added.

    A rate limit that ends the call (no policy, attempts exhausted, reset over the cap, wait
    stopped) marks `latch` before it raises `TrackerRateLimited`; a retried success never
    does. `latch` is `None` only for the `rate_limit` read.

    `access` (GH-1091, ADR-0107) is how the caller reaches GitHub; `None` is the path above,
    unchanged. With one, a retried gateway error or rate limit also reads the HTTP headers
    `gh api -i` left in stdout (`split_response`); a stdout with none falls to today's wait.
    A gateway error then waits what `wait_from` says (`retry-after`, then
    `x-ratelimit-reset`, then the backoff). A rate limit still reads `gh api rate_limit` first
    (`resets_at` comes only from that read) and uses the headers only when it gave nothing. A
    header wait over `retry.max_wait_s` neither sleeps nor clamps: it ends as the kind's error
    saying GitHub asked to wait that long. A timeout always waits the backoff. The kind is
    decided from stderr alone, so a secondary 403 or a 429 stays a refusal.

    `write` says whether the call may change GitHub; `None` lets `is_write(args)` decide. Only
    with `access.gate` and a write does the call take a turn (`gate.take`), on every attempt,
    right before `gh` launches: a retry takes a new turn. The call's wait is bounded by
    `gate.cap_s` in all, turn waits and retry sleeps together; a retry wait longer than what is
    left is never shortened, it ends as the kind's error with no sleep. A turn that is refused
    or whose wait was stopped writes one line and raises `TrackerTurnRefused`, and `gh` never
    launches. No such line holds `gh` output, and no metric, label or span attribute is added.
    With no gate, or for a read, every path is the one above.

    `call` (GH-1089) is the name of the call in every log line, turn line and message this
    function writes; `None` is the first two arguments, as before. A write moved to `gh api`
    passes its subcommand name (`pr create`), so its wording does not become `api -i`.

    `calls` (GH-990) counts each attempt by `kind_of(args)`, once, immediately before `run`
    (after the write turn, so a refused or stopped turn records nothing), with or without a
    retry policy; a rate-limit probe counts as `api`. `None` records nothing and changes
    nothing."""
    if call is None:
        call = " ".join(args[:2])
    attempt = 1
    last_reset: float | None = None
    gate = access.gate if access is not None else None
    if gate is not None and not (write if write is not None else is_write(args)):
        gate = None
    waited = 0.0
    while True:
        if gate is not None:
            waited += _take_turn(gate, call, max(gate.cap_s - waited, 0.0), log)
        if calls is not None:
            calls.record(kind_of(args))
        try:
            result = run(["gh", *args], cwd=cwd, capture_output=True, text=True, check=True)
        except FileNotFoundError as exc:
            raise ValueError(not_installed) from exc
        except subprocess.CalledProcessError as exc:
            _observe(access, args, exc.stdout)
            stderr = exc.stderr.strip()
            status = http_status(stderr)
            kind = _retryable_kind(exc.returncode, stderr)
            if retry is None and kind == "rate_limited":
                if latch is not None:
                    latch.mark()
                message = f"gh {call} {_PHRASES[kind]}"
                log(f"agentic: {message}; this read fails and the next round retries")
                raise TrackerRateLimited(_with_status(message, status), status=status) from exc
            if retry is None:
                kind = None
            response = (
                _response_of(exc)
                if access is not None and kind in ("transient", "rate_limited")
                else None
            )
            if kind is None:
                marker = _unreachable_marker(exc.returncode, stderr)
                if marker is not None and retry is None:
                    message = f"gh {call} could not reach GitHub ({marker})"
                    log(f"agentic: {message}; this read fails and the next round retries")
                    raise TrackerUnreachable(message) from exc
                # A plain `ValueError` with no policy: ADR-0050, byte for byte as before.
                message = _with_status(failed(stderr), status)
                if retry is None:
                    raise ValueError(message) from exc
                raise TrackerRefused(message, status=status) from exc
            cause: BaseException = exc
        except subprocess.TimeoutExpired as exc:
            if retry is None or not retry_timeouts:
                message = f"gh {call} timed out after {exc.timeout:g} s"
                log(f"agentic: {message}; this read fails and the next round retries")
                raise TrackerTimedOut(message) from exc
            kind = "timed_out"
            status = None
            response = None
            cause = exc
        else:
            _observe(access, args, result.stdout)
            return result.stdout.strip()
        assert retry is not None  # only a policy reaches a retryable kind
        wait = _retry_wait(kind, attempt, retry, run, cwd, call, response, calls)
        seconds, giving_up = wait.seconds, wait.giving_up
        if wait.reset is not None:
            last_reset = wait.reset
        if giving_up is None and gate is not None:
            left = max(gate.cap_s - waited, 0.0)
            if seconds > left:
                giving_up = (
                    f"gh {call} {_PHRASES[kind]}; its wait is {seconds:g} s, "
                    f"over the {left:g} s left of its {gate.cap_s:g} s write bound"
                )
        if giving_up is None:
            log(
                f"agentic: gh {call} {_PHRASES[kind]}; "
                f"retrying in {seconds:g} s (attempt {attempt}/{retry.attempts})"
            )
            if retry.wait(seconds):
                waited += seconds
                attempt += 1
                continue
            giving_up = f"gh {call} {_PHRASES[kind]}; the wait was stopped"
        elif kind == "rate_limited" and last_reset is not None:
            # Over the cap, or the attempts ran out: the one reset GitHub stated.
            if latch is not None:
                latch.mark()
            raise TrackerRateLimited(
                _with_status(giving_up, status),
                status=status,
                resets_at=datetime.fromtimestamp(last_reset, tz=UTC),
            ) from cause
        if kind == "rate_limited" and latch is not None:
            latch.mark()
        raise _ERRORS[kind](_with_status(giving_up, status), status=status) from cause


def stream_gh(
    args: Sequence[str],
    *,
    cwd: Path | str | None,
    max_bytes: int,
    timeout_s: float,
    tail: bool = False,
    calls: GhCallLog | None = None,
) -> StreamRead:
    """`bounded_stream` of `gh <args>` (GH-990): `args` excludes `gh`, which this function
    prepends, so a caller that already wrote it gets a `ValueError`. Records one call by
    `kind_of(args)` before the process starts. stderr stays closed (`bounded_stream` sends it
    to DEVNULL), so a streamed read cannot be classified as rate-limited here."""
    if args and args[0] == "gh":
        raise ValueError("stream_gh takes the arguments without the leading gh")
    if calls is not None:
        calls.record(kind_of(args))
    return bounded_stream(
        ["gh", *args], cwd=cwd, max_bytes=max_bytes, timeout_s=timeout_s, tail=tail
    )


__all__ = [
    "GH_DRAIN_S",
    "GH_EXIT_AUTH",
    "GH_EXEMPT_WAIT_MAX_S",
    "GH_RATE_WAIT_MAX_S",
    "GH_TIMEOUT_S",
    "GH_TRANSIENT_MARKERS",
    "GH_TRANSIENT_STATUSES",
    "GH_UNREACHABLE_MARKERS",
    "GhRetry",
    "RateLimitLatch",
    "StreamRead",
    "bounded_run",
    "bounded_stream",
    "graphql_rate_limited",
    "http_status",
    "parse_rate_limit",
    "print_line",
    "read_rate_limit_document",
    "run_gh",
    "stream_gh",
]
