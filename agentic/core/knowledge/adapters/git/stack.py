"""`ProductStack` over git: `.agentic/stack.yaml` as a given commit holds it."""

from __future__ import annotations

import posixpath
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import yaml

from ....process.application.ports import RiskArea
from ....process.domain.design import PROTOTYPE_FILES_MAX, Design, PrototypeListing
from ....process.domain.docs import Docs
from ....process.domain.performance import Scenario
from ....process.domain.presubmit import ApiBreakLine, CiCover, CiDispatch, RerunForm
from ....process.domain.run_check import Verification
from ....process.domain.suppressions import Forbidden
from ...domain import stack


class GitStack:
    def __init__(self, product_dir: Path):
        self.product_dir = product_dir

    def checks(self, revision: str) -> dict[str, str]:
        data, source = self._declaration(revision)
        return stack.checks(data, source)

    def setup(self, revision: str) -> dict[str, str]:
        data, source = self._declaration(revision)
        return stack.setup(data, source)

    def witness(self, revision: str) -> str | None:
        data, source = self._declaration(revision)
        return stack.witness(data, source)

    def parallel_checks(self, revision: str) -> bool:
        data, source = self._declaration(revision)
        return stack.parallel_checks(data, source)

    def ci(self, revision: str) -> tuple[str, ...]:
        data, source = self._declaration(revision)
        return stack.ci(data, source)

    def api_break_line(self, revision: str) -> ApiBreakLine | None:
        data, source = self._declaration(revision)
        return stack.api_break_line(data, source)

    def affected_checks(self, revision: str) -> dict[str, str]:
        data, source = self._declaration(revision)
        return stack.affected_checks(data, source)

    def affected_fallback(self, revision: str) -> tuple[str, ...]:
        data, source = self._declaration(revision)
        return stack.affected_fallback(data, source)

    def delivery_checks(self, revision: str) -> tuple[str, ...]:
        data, source = self._declaration(revision)
        return stack.delivery_checks(data, source)

    def rerun_checks(self, revision: str) -> dict[str, RerunForm]:
        data, source = self._declaration(revision)
        return stack.rerun_checks(data, source)

    def ci_covers(self, revision: str) -> Mapping[str, CiCover]:
        data, source = self._declaration(revision)
        return stack.ci_covers(data, source)

    def ci_dispatch(self, revision: str) -> CiDispatch | None:
        data, source = self._declaration(revision)
        return stack.ci_dispatch(data, source)

    def check_budgets(self, revision: str) -> dict[str, float]:
        data, source = self._declaration(revision)
        return stack.check_budgets(data, source)

    def verifications(self, revision: str) -> dict[str, Verification]:
        data, source = self._declaration(revision)
        return stack.verifications(data, source)

    def check_timeouts(self, revision: str) -> dict[str, float]:
        data, source = self._declaration(revision)
        return stack.check_timeouts(data, source)

    def not_ready_exit(self, revision: str) -> dict[str, int]:
        data, source = self._declaration(revision)
        return stack.not_ready_exit(data, source)

    def merge_inert(self, revision: str) -> tuple[str, ...]:
        """The globs master may gain without a recorded pass going stale. A revision that
        cannot be read -- not fetched, no file, YAML that does not parse, not a mapping, a
        key the system does not know -- reads `()`, never raises and never falls back to
        another revision: what cannot be read is not covered. A key that is there but
        broken still raises `ValueError`, as it does for every other key."""
        try:
            data, source = self._declaration(revision)
        except (ValueError, yaml.YAMLError):
            return ()
        if not isinstance(data, dict) or any(key not in stack.KEYS for key in data):
            return ()
        return stack.merge_inert(data, source)

    def adr_naming(self, revision: str) -> Literal["numbered", "dated"]:
        """How the product names its ADRs as `revision` declares it (GH-611). A revision that
        cannot be read -- not fetched, no file, YAML that does not parse, not a mapping, a key
        the system does not know -- reads `numbered`, the numbering of today: nothing is ever
        inferred from file names, and an unreadable stack never renames an ADR. A value that is
        there but wrong still raises `ValueError`, as every other key does."""
        try:
            data, source = self._declaration(revision)
        except (ValueError, yaml.YAMLError):
            return "numbered"
        if not isinstance(data, dict) or any(key not in stack.KEYS for key in data):
            return "numbered"
        return stack.adr_naming(data, source)

    def stacking(self, revision: str) -> bool:
        """The stacking switch at `revision`. YAML that does not parse raises `ValueError`, as
        a wrong value does, so the one caller (the poller's launch judgement) reads it as off."""
        try:
            data, source = self._declaration(revision)
        except yaml.YAMLError as error:
            raise ValueError(f"stack declaration at {revision}: not valid YAML: {error}") from error
        return stack.stacking(data, source)

    def hotspots(self, revision: str) -> tuple[str, ...]:
        data, source = self._declaration(revision)
        return stack.hotspots(data, source)

    def footprint_ignore(self, revision: str) -> tuple[str, ...]:
        data, source = self._declaration(revision)
        return stack.footprint_ignore(data, source)

    def footprint_admission(self, revision: str) -> bool:
        data, source = self._declaration(revision)
        return stack.footprint_admission(data, source)

    def merge_disjoint(self, revision: str) -> bool:
        """The merge_disjoint switch at `revision`. YAML that does not parse raises
        `ValueError`, as a wrong value does, so a caller reads it as off."""
        try:
            data, source = self._declaration(revision)
        except yaml.YAMLError as error:
            raise ValueError(f"stack declaration at {revision}: not valid YAML: {error}") from error
        return stack.merge_disjoint(data, source)

    def risk_areas(self, revision: str) -> tuple[RiskArea, ...]:
        data, source = self._declaration(revision)
        return tuple(
            RiskArea(area.id, area.description, area.paths)
            for area in stack.risk_areas(data, source)
        )

    def forbidden(self, revision: str) -> tuple[Forbidden, ...]:
        data, source = self._declaration(revision)
        return stack.forbidden(data, source)

    def product(self, revision: str = "HEAD") -> str:
        """The product's name, HEAD by default and not the task's base: the name says who
        the repository is, and a task older than the key would otherwise resume with no
        name at all (`domain/stack.py`)."""
        data, source = self._declaration(revision)
        return stack.product(data, source)

    def design(self, revision: str) -> Design | None:
        data, source = self._declaration(revision)
        return stack.design(data, source)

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
        data, source = self._declaration(revision)
        return stack.docs(data, source)

    def docs_pathspecs(self, block: Docs) -> tuple[str, ...]:
        return stack.docs_pathspecs(block)

    def generated(self, revision: str) -> tuple[str, ...]:
        data, source = self._declaration(revision)
        return stack.generated(data, source)

    def performance(self, revision: str) -> dict[str, Scenario]:
        data, source = self._declaration(revision)
        return stack.performance(data, source)

    def _declaration(self, revision: str) -> tuple[object, object]:
        """The file as `revision` holds it. Absent, the run stops: there is no default to
        fall back on, and a product that declares nothing is told what to write (#36)."""
        spec = f"{revision}:{stack.OVERLAY}"
        if self._git("cat-file", "-e", spec).returncode == 0:
            return yaml.safe_load(self._git("show", spec).stdout), spec
        if self._git("rev-parse", "--verify", "-q", f"{revision}^{{commit}}").returncode:
            raise ValueError(f"no commit {revision!r} in {self.product_dir}")
        raise stack.not_declared(spec)

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=self.product_dir, capture_output=True, text=True, check=False
        )
