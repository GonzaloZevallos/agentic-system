"""`ProductStack` over git: `.agentic/stack.yaml` as a given commit holds it."""

from __future__ import annotations

import posixpath
import re
import subprocess
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

import yaml

from ....process.application.ports import InternalPaths, RiskArea
from ....process.domain.design import PROTOTYPE_FILES_MAX, Design, PrototypeListing
from ....process.domain.docs import Docs
from ....process.domain.performance import Scenario
from ....process.domain.presubmit import ApiBreakLine, CiCover, CiDispatch, RerunForm
from ....process.domain.run_check import Verification
from ....process.domain.security_surface import SecurityArea
from ....process.domain.suppressions import Forbidden
from ...domain import internal_declaration, stack

T = TypeVar("T")

# The only key names a warning prints: a name from a file the system did not write never
# reaches a terminal unless it is this plain. `fullmatch`, so a trailing newline is no match.
PRINTABLE_KEY = re.compile(r"[a-z][a-z0-9_]{0,40}")
# How many (revision, unknown keys) pairs one reader remembers having warned about.
WARNED_MAX = 256


def _ignore(line: str) -> None:
    """The warn of a reader that was given none (a null object: nothing asks whether it has one)."""


@dataclass(frozen=True)
class Declared:
    """What a revision's stack file holds: the keys this system knows, the names of those it does
    not (sorted) and the source that names the revision."""

    known: dict[str, Any]
    unknown: tuple[str, ...]
    source: str

    def closed(self, default: T) -> T | None:
        """`default` when the file declares a key this system does not know, else `None`: the
        answer of a gate that cannot tell what that key would have changed."""
        return default if self.unknown else None


class GitStack:
    """The stack as git holds it. Tolerant of what a newer system added: a top-level key this
    system does not know is dropped here, once, with a warning, and never reaches the strict
    domain. An accessor whose value is a permission falls back to its closed default while any
    such key is there (`FAILS_CLOSED` in the classification test); the others read what they
    know."""

    def __init__(self, product_dir: Path, warn: Callable[[str], None] = _ignore):
        self.product_dir = product_dir
        self._warn = warn
        self._lock = threading.Lock()
        # Insertion-ordered, oldest first: a poller that runs for days never grows it past the cap.
        self._warned: dict[tuple[str, frozenset[str]], None] = {}

    def checks(self, revision: str) -> dict[str, str]:
        declared = self._declaration(revision)
        return stack.checks(declared.known, declared.source)

    def setup(self, revision: str) -> dict[str, str]:
        declared = self._declaration(revision)
        return stack.setup(declared.known, declared.source)

    def witness(self, revision: str) -> str | None:
        declared = self._declaration(revision)
        return stack.witness(declared.known, declared.source)

    def parallel_checks(self, revision: str) -> bool:
        declared = self._declaration(revision)
        return stack.parallel_checks(declared.known, declared.source)

    def ci(self, revision: str) -> tuple[str, ...]:
        declared = self._declaration(revision)
        return stack.ci(declared.known, declared.source)

    def api_break_line(self, revision: str) -> ApiBreakLine | None:
        declared = self._declaration(revision)
        return stack.api_break_line(declared.known, declared.source)

    def affected_checks(self, revision: str) -> dict[str, str]:
        declared = self._declaration(revision)
        return stack.affected_checks(declared.known, declared.source)

    def affected_fallback(self, revision: str) -> tuple[str, ...]:
        declared = self._declaration(revision)
        return stack.affected_fallback(declared.known, declared.source)

    def delivery_checks(self, revision: str) -> tuple[str, ...]:
        declared = self._declaration(revision)
        return stack.delivery_checks(declared.known, declared.source)

    def full_on_ci(self, revision: str) -> tuple[str, ...]:
        declared = self._declaration(revision)
        return stack.full_on_ci(declared.known, declared.source)

    def rerun_checks(self, revision: str) -> dict[str, RerunForm]:
        declared = self._declaration(revision)
        return stack.rerun_checks(declared.known, declared.source)

    def ci_covers(self, revision: str) -> Mapping[str, CiCover]:
        declared = self._declaration(revision)
        return stack.ci_covers(declared.known, declared.source)

    def ci_dispatch(self, revision: str) -> CiDispatch | None:
        declared = self._declaration(revision)
        return stack.ci_dispatch(declared.known, declared.source)

    def check_budgets(self, revision: str) -> dict[str, float]:
        declared = self._declaration(revision)
        return stack.check_budgets(declared.known, declared.source)

    def verifications(self, revision: str) -> dict[str, Verification]:
        declared = self._declaration(revision)
        return stack.verifications(declared.known, declared.source)

    def check_timeouts(self, revision: str) -> dict[str, float]:
        declared = self._declaration(revision)
        return stack.check_timeouts(declared.known, declared.source)

    def not_ready_exit(self, revision: str) -> dict[str, int]:
        declared = self._declaration(revision)
        return stack.not_ready_exit(declared.known, declared.source)

    def merge_inert(self, revision: str) -> tuple[str, ...]:
        """The globs master may gain without a recorded pass going stale. A revision that
        cannot be read -- not fetched, no file, YAML that does not parse, not a mapping -- reads
        `()`, never raises and never falls back to another revision: what cannot be read is not
        covered. So does one that declares a key this system does not know (`closed`). A key that
        is there but broken still raises `ValueError`, as it does for every other key."""
        try:
            declared = self._declaration(revision)
        except ValueError:
            return ()
        if not declared.known:
            return ()
        value = stack.merge_inert(declared.known, declared.source)
        closed = declared.closed(())
        return value if closed is None else closed

    def adr_naming(self, revision: str) -> Literal["numbered", "dated"]:
        """How the product names its ADRs as `revision` declares it (GH-611). A revision that
        cannot be read -- not fetched, no file, YAML that does not parse, not a mapping, or a key
        this system does not know -- reads `numbered`, the numbering of today: nothing is ever
        inferred from file names, and an unreadable stack never renames an ADR. A value that is
        there but wrong still raises `ValueError`, as every other key does."""
        try:
            declared = self._declaration(revision)
        except ValueError:
            return "numbered"
        if not declared.known:
            return "numbered"
        value = stack.adr_naming(declared.known, declared.source)
        fallback: Literal["numbered", "dated"] = "numbered"
        closed = declared.closed(fallback)
        return value if closed is None else closed

    def stacking(self, revision: str) -> bool:
        """The stacking switch at `revision`. A stack that cannot be read raises
        `StackUnreadable`, a `ValueError` like a wrong value, so the one caller (the poller's
        launch judgement) reads it as off; an unknown key reads it off too."""
        declared = self._declaration(revision)
        value = stack.stacking(declared.known, declared.source)
        closed = declared.closed(False)
        return value if closed is None else closed

    def hotspots(self, revision: str) -> tuple[str, ...]:
        declared = self._declaration(revision)
        return stack.hotspots(declared.known, declared.source)

    def footprint_ignore(self, revision: str) -> tuple[str, ...]:
        declared = self._declaration(revision)
        return stack.footprint_ignore(declared.known, declared.source)

    def footprint_admission(self, revision: str) -> bool:
        """Footprint-aware admission at `revision`. An unknown key reads it on, the default."""
        declared = self._declaration(revision)
        value = stack.footprint_admission(declared.known, declared.source)
        closed = declared.closed(True)
        return value if closed is None else closed

    def merge_disjoint(self, revision: str) -> bool:
        """The merge_disjoint switch at `revision`. A stack that cannot be read raises
        `StackUnreadable`, a `ValueError`, so a caller reads it as off; an unknown key reads it
        off too."""
        declared = self._declaration(revision)
        value = stack.merge_disjoint(declared.known, declared.source)
        closed = declared.closed(False)
        return value if closed is None else closed

    def merge_batch(self, revision: str) -> bool:
        """The merge_batch switch at `revision`. A stack that cannot be read raises
        `StackUnreadable`, a `ValueError`, so the caller reads it as off; an unknown key reads it
        off too."""
        declared = self._declaration(revision)
        value = stack.merge_batch(declared.known, declared.source)
        closed = declared.closed(False)
        return value if closed is None else closed

    def risk_areas(self, revision: str) -> tuple[RiskArea, ...]:
        declared = self._declaration(revision)
        return tuple(
            RiskArea(area.id, area.description, area.paths)
            for area in stack.risk_areas(declared.known, declared.source)
        )

    def internal_paths(self, revision: str) -> InternalPaths:
        """A permission: a stack that cannot be read, or that declares a key this system does not
        know, reads both lists empty. An invalid declaration raises `InvalidInternalPaths`, also
        beside an unknown key."""
        try:
            declared = self._declaration(revision)
        except ValueError:
            return InternalPaths((), ())
        value = internal_declaration.internal_paths(declared.known, declared.source)
        closed = declared.closed(internal_declaration.CLOSED)
        found = value if closed is None else closed
        return InternalPaths(found.tests, found.other)

    def security_paths(self, revision: str) -> Mapping[SecurityArea, tuple[str, ...]]:
        declared = self._declaration(revision)
        return stack.security_paths(declared.known, declared.source)

    def forbidden(self, revision: str) -> tuple[Forbidden, ...]:
        declared = self._declaration(revision)
        return stack.forbidden(declared.known, declared.source)

    def product(self, revision: str = "HEAD") -> str:
        """The product's name, HEAD by default and not the task's base: the name says who
        the repository is, and a task older than the key would otherwise resume with no
        name at all (`domain/stack.py`)."""
        declared = self._declaration(revision)
        return stack.product(declared.known, declared.source)

    def design(self, revision: str) -> Design | None:
        declared = self._declaration(revision)
        return stack.design(declared.known, declared.source)

    def prototype_files(self, revision: str, design: Design) -> PrototypeListing:
        """The files under the design's prototype as `revision` holds them (never the working
        tree). Never raises and never keeps git's text: a whole-repo prototype is not listed
        (and git is not called), more than `PROTOTYPE_FILES_MAX` files is `over_cap`, and any
        git failure is `unreadable`."""
        prototype = posixpath.normpath(design.prototype)
        if prototype == ".":
            return PrototypeListing((), "whole_repo")
        try:
            done = subprocess.run(
                ["git", "ls-tree", "-r", "--name-only", "-z", revision, "--", f"{prototype}/"],
                cwd=self.product_dir,
                capture_output=True,
                check=False,
            )
        except OSError:
            return PrototypeListing((), "unreadable")
        if done.returncode != 0:
            return PrototypeListing((), "unreadable")
        names = [n for n in done.stdout.decode("utf-8", errors="replace").split("\0") if n]
        if len(names) > PROTOTYPE_FILES_MAX:
            return PrototypeListing((), "over_cap")
        return PrototypeListing(tuple(sorted(names)), "listed")

    def docs(self, revision: str) -> Docs | None:
        declared = self._declaration(revision)
        return stack.docs(declared.known, declared.source)

    def docs_pathspecs(self, block: Docs) -> tuple[str, ...]:
        return stack.docs_pathspecs(block)

    def generated(self, revision: str) -> tuple[str, ...]:
        declared = self._declaration(revision)
        return stack.generated(declared.known, declared.source)

    def performance(self, revision: str) -> dict[str, Scenario]:
        declared = self._declaration(revision)
        return stack.performance(declared.known, declared.source)

    def _declaration(self, revision: str) -> Declared:
        """The file as `revision` holds it, split into the keys this system knows and the ones it
        does not. Absent, the run stops: there is no default to fall back on, and a product that
        declares nothing is told what to write (#36). A commit that is not there and YAML that
        does not parse are `StackUnreadable`, with no git or YAML text in the message."""
        spec = f"{revision}:{stack.OVERLAY}"
        if self._git("cat-file", "-e", spec).returncode != 0:
            if self._git("rev-parse", "--verify", "-q", f"{revision}^{{commit}}").returncode:
                raise stack.StackUnreadable(f"no commit {revision!r} in {self.product_dir}")
            raise stack.not_declared(spec)
        try:
            data = yaml.safe_load(self._git("show", spec).stdout)
        except yaml.YAMLError as error:
            raise stack.StackUnreadable(f"{spec}: not valid YAML") from error
        known, unknown = stack.split_declared(data, spec)
        declared = Declared(known, unknown, spec)
        self._warn_once(revision, declared)
        return declared

    def _warn_once(self, revision: str, declared: Declared) -> None:
        """Say, at most once per revision and set of names, that keys were ignored. Decided and
        recorded under the lock; the warn runs outside it and nothing it raises gets out."""
        if not declared.unknown:
            return
        key = (revision, frozenset(declared.unknown))
        with self._lock:
            if key in self._warned:
                return
            self._warned[key] = None
            while len(self._warned) > WARNED_MAX:
                del self._warned[next(iter(self._warned))]
        names = [name for name in declared.unknown if PRINTABLE_KEY.fullmatch(name)]
        if hidden := len(declared.unknown) - len(names):
            names.append(f"+{hidden} unprintable")
        try:
            self._warn(
                f"agentic: stack: {declared.source}: ignoring unknown key(s) {', '.join(names)}"
            )
        except Exception:
            pass

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=self.product_dir, capture_output=True, text=True, check=False
        )
