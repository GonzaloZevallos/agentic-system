"""The security axis of the technical review (GH-1586): what a non-empty security surface changes
in the reviewer's one call, and how its answer is settled. With an empty surface every function
here gives back today's behaviour. Stateless; the only read is the block, through the port."""

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from agentic.shared.configuration import ReviewMode

from ..domain import rules, security_findings
from ..domain.roles import Role
from ..domain.schemas import SecurityReview
from ..domain.security_surface import SECURITY_AREAS, SecurityArea
from ..domain.spec_brief import SECURITY_BLOCK
from ..domain.task import INTEGRATION
from .ports import Prompts


def review_mode(
    configured: ReviewMode, subtask_id: str, surface: Sequence[SecurityArea]
) -> ReviewMode:
    """The mode the review runs in: a unit with a surface never gets the light reviewer. The
    integration keeps the configured mode, since it gets the full reviewer in every one."""
    if configured == "light" and subtask_id != INTEGRATION and surface:
        return "full"
    return configured


def block_text(surface: Sequence[SecurityArea], prompts: Prompts) -> str:
    """The text the reviewer's system prompt gets for `surface`: the checklist and the line of
    the touched areas, or `""`. The line is built from the ids of `SECURITY_AREAS` alone, never
    from a path, a brief or model text."""
    if not surface:
        return ""
    areas = ", ".join(area for area in SECURITY_AREAS if area in surface)
    return f"{prompts.spec_block(SECURITY_BLOCK).rstrip()}\n\nAreas this change touches: {areas}."


def reviewer_with_axis(
    role: Role, surface: Sequence[SecurityArea], prompts: Prompts
) -> tuple[Role, str]:
    """The reviewer to run and the `tiers` text it takes: `role` and `""` without a surface."""
    if not surface:
        return role, ""
    return replace(role, schema=SecurityReview), block_text(surface, prompts)


def settle(
    data: dict[str, Any], surface: Sequence[SecurityArea]
) -> tuple[list[dict[str, Any]], list[str], str]:
    """The reviewer's rows as the verdict counts them, a line per lowering, and the security
    detail as Markdown, private to the task document. With a surface, `data` is that of a
    `SecurityReview` and the chain is `security_findings.settled`."""
    if surface:
        result = security_findings.settled(data)
        return result.rows, result.lowered, security_findings.render_findings(result.items)
    findings, landed = rules.lower_landing_blocks(data["findings"])
    findings, unbacked = rules.lower_unbacked_blocks(findings)
    return findings, [*landed, *unbacked], ""
