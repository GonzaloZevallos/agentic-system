import os
from pathlib import Path

import pytest

from agentic.core.process.domain.gh_calls import GH_CALL_KINDS, GhCallKind
from agentic.shared import stage0 as stage0_paths

REAL_STAGE0_ROOT = stage0_paths.DEFAULT_ROOT
"""What `DEFAULT_ROOT` is on import, before `no_real_stage0_root` replaces it."""


def zero_calls(**overrides: int) -> dict[GhCallKind, int]:
    """Every `GhCallKind` at zero but the ones given; a name that is not a kind is an error,
    so a test cannot pin a count under a kind that does not exist."""
    unknown = set(overrides) - set(GH_CALL_KINDS)
    if unknown:
        raise KeyError(f"not gh call kinds: {sorted(unknown)}")
    counts: dict[GhCallKind, int] = dict.fromkeys(GH_CALL_KINDS, 0)
    for kind in GH_CALL_KINDS:
        if kind in overrides:
            counts[kind] = overrides[kind]
    return counts


@pytest.fixture
def anyio_backend():
    return "asyncio"


def git_ceiling(base: Path, previous: str | None) -> str:
    """The `GIT_CEILING_DIRECTORIES` value that stops git's upward search at the parent of
    `base` (pytest's base temporary directory), keeping what `previous` already held."""
    ceiling = str(base.resolve().parent)
    return ceiling if not previous else f"{previous}{os.pathsep}{ceiling}"


@pytest.fixture(autouse=True, scope="session")
def git_stops_at_the_temporary_directory(tmp_path_factory):
    """A test's temporary directory is never inside a repository, wherever `TMPDIR` points.
    When it sits under a checkout (the delivery gate's does: `.agentic/tmp/<task>/`), a
    "plain directory" would resolve to that checkout's repository and the tests of "not a
    repository" and of "runs on its own checkout" would fail for a reason that is not the
    code's. `GIT_CEILING_DIRECTORIES` stops git's upward search at pytest's base directory;
    a repository a test creates inside its own `tmp_path` is still found."""
    previous = os.environ.get("GIT_CEILING_DIRECTORIES")
    os.environ["GIT_CEILING_DIRECTORIES"] = git_ceiling(tmp_path_factory.getbasetemp(), previous)
    yield
    if previous is None:
        os.environ.pop("GIT_CEILING_DIRECTORIES", None)
    else:
        os.environ["GIT_CEILING_DIRECTORIES"] = previous


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    """No AGENTIC_* from the shell or `.env` leaks into a test."""
    import os

    for name in list(os.environ):
        if name.startswith("AGENTIC_"):
            monkeypatch.delenv(name)
    # Nor the collector's endpoint: a test never exports telemetry.
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setattr("agentic.cli.load_dotenv", lambda: None)


@pytest.fixture(autouse=True)
def fresh_process_call_log():
    """`composition.process_call_log` is cached for the process: each test starts with a new
    one, so a count recorded by one test never reaches another (GH-990)."""
    from agentic import composition

    composition.process_call_log.cache_clear()
    yield
    composition.process_call_log.cache_clear()


@pytest.fixture(autouse=True)
def no_real_run_registry(tmp_path, monkeypatch):
    """GH-137: `Configuration.run_registry_dir` defaults under `XDG_STATE_HOME`
    (`_default_run_registry_dir`'s own `default_factory`, read by pydantic directly --
    never through the generic `AGENTIC_RUN_REGISTRY_DIR` override unless a test
    builds its `Configuration` through `from_sources`). Redirecting `XDG_STATE_HOME`
    itself is the one point that covers both construction paths, so no test --
    `cli._run`/`_resume` included, with no `registry=` of their own -- ever registers a
    live run under the real `~/.local/state/agentic/runs` of the machine running the
    suite. A test that wants the real default back overrides this with its own
    `monkeypatch.setenv`/`delenv`, same as any other fixture value."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))


@pytest.fixture(autouse=True)
def no_real_scratch_root(tmp_path, monkeypatch):
    """GH-397: `Configuration.scratch_dir` defaults under `XDG_CACHE_HOME` (its own
    `default_factory`, read by pydantic directly) and is overridden by `AGENTIC_SCRATCH_DIR`
    only through `from_sources`. Both point into the test's own `tmp_path`, to the same
    place, so no test creates a directory under the real `~/.cache` whichever way it builds
    its `Configuration`. `isolated_env` clears the other `AGENTIC_*` first. A test that wants
    another root sets its own `AGENTIC_SCRATCH_DIR` or passes `scratch_dir=`."""
    cache = tmp_path / "xdg-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("AGENTIC_SCRATCH_DIR", str(cache / "agentic" / "scratch"))


@pytest.fixture(autouse=True)
def no_real_stage0_root(tmp_path, monkeypatch):
    """GH-736: `agentic poll`'s dispatch wires the rotation store and the heartbeats on
    `stage0.DEFAULT_ROOT`, read at call time, and a poller on a real argv0 re-execs onto its
    `current`. Pointing it into the test's own `tmp_path` means no test reads or writes under
    the real `~/.agentic-stage0s`. A test of the real default reads `REAL_STAGE0_ROOT`."""
    monkeypatch.setattr(stage0_paths, "DEFAULT_ROOT", tmp_path / "stage0s")


@pytest.fixture(autouse=True)
def no_real_inhibitor(monkeypatch):
    """GH-176: `_run`/`_resume` hold a logind inhibitor for their lifetime; a test that
    runs one must not take a real sleep/shutdown lock on the machine running the suite.
    A test of the warning itself overrides this with its own `cli.inhibitor`."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    @contextmanager
    def nothing(why):
        yield None

    # The module `cli` holds is replaced, never `inhibitor.hold` itself: the adapter's own
    # tests use the real one.
    monkeypatch.setattr("agentic.cli.inhibitor", SimpleNamespace(hold=nothing))


@pytest.fixture(autouse=True)
def no_real_cpu_placement(monkeypatch):
    """GH-1623: `default_ports` wires an adapter whose `lower()` moves and renices the process
    that calls it. A test composes a no-op instead, so none lowers pytest's own priority. A
    test of the adapter runs the real one in a child process."""
    from tests.fakes import NoCpuPlacement

    monkeypatch.setattr("agentic.composition.SystemdCpuPlacement", NoCpuPlacement)


@pytest.fixture(autouse=True)
def no_real_langfuse_transport(monkeypatch):
    """GH-283: a test never reaches the real Langfuse. `LangfuseScores` reads
    `urllib_transport` from its module at call time (`transport or urllib_transport`), so
    replacing it here makes any writer built without an injected transport fail loudly.
    Together with `isolated_env` unsetting `OTEL_EXPORTER_OTLP_ENDPOINT`, both the score
    path and the OTLP exporter are closed. A test of the real transport imports
    `urllib_transport` at its own module import (before this runs) and injects it."""

    def unreachable(url, body, headers, timeout_s):
        raise AssertionError("the real Langfuse transport is not reachable from tests")

    monkeypatch.setattr(
        "agentic.core.measurement.adapters.langfuse.scores.urllib_transport", unreachable
    )
