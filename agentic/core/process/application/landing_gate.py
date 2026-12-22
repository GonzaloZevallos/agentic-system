"""The fast-tier gate the landing steps run over their own checkout (GH-585): the product's
`delivery_checks` as the task's base declares them, never its whole suite, which the merge gate
judges over the pushed head. It is the one construction those steps share."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agentic.shared.configuration import Configuration

from ..domain.check_schedule import CheckPriority
from ..domain.presubmit import CheckResult, gate_verdict
from .ports import Ports
from .presubmit import CheckoutPresubmit, fast_tier, readiness_of, reuse_of


def build_landing_gate(
    ports: Ports,
    cfg: Configuration,
    path: Path,
    before: str,
    base: str,
    *,
    priority: CheckPriority,
) -> CheckoutPresubmit:
    """The gate over the checkout at `path`, not yet run, measured from `before`, with the
    checks of `base`. The caller picks the `priority`."""
    return CheckoutPresubmit(
        ports,
        path,
        before,
        fast_tier(ports.stack.checks(base), ports.stack.delivery_checks(base)),
        cfg.check_timeout_s,
        priority=priority,
        wait_max_s=cfg.check_wait_max_s,
        witness=ports.stack.witness(base),
        parallel=ports.stack.parallel_checks(base),
        reuse=reuse_of(ports, base),
        rerun_forms=ports.stack.rerun_checks(base),
        readiness=readiness_of(ports, base, cfg.check_cores),
    )


@dataclass(frozen=True)
class LandingGateRun:
    """What one run of the gate left. `verdict` and `results` are both `None` when the gate left
    no results (it refused before any check, or had nothing to check): never green."""

    verdict: Literal["green", "red", "timed_out"] | None
    results: list[CheckResult] | None
    refusal: str | None

    @property
    def green(self) -> bool:
        """Results present, none red or timed out, and the gate refused nothing."""
        return self.results is not None and self.verdict == "green" and self.refusal is None


def run_landing_gate(
    ports: Ports,
    cfg: Configuration,
    path: Path,
    before: str,
    base: str,
    *,
    priority: CheckPriority,
) -> LandingGateRun:
    """Build the gate, call it once and judge what it left once: no rejection loop."""
    gate = build_landing_gate(ports, cfg, path, before, base, priority=priority)
    refusal = gate()
    results = gate.results
    verdict = None if results is None else gate_verdict(results)
    return LandingGateRun(verdict, results, refusal)
