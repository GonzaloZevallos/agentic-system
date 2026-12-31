"""`RoleSchemaGuard`, the one implementation of the `SchemaGuard` port (glossary: Guarda
de esquema): wraps `schemas.validate` -- the only source of validity anywhere in this
mechanism -- and caps its own denials at one per instance, the shape
`CheckoutPresubmit.refusals` already has for the Puerta de entrega."""

from agentic.core.process.application.schema_guard import RoleSchemaGuard
from agentic.core.process.domain.schemas import Delivery

INVALID = {"markdown": "### Changes\n\nx"}
VALID = {"markdown": "### Changes\n\nx", "summary": "s", "assumptions": []}


def test_denies_an_invalid_delivery_with_the_missing_keys():
    guard = RoleSchemaGuard(Delivery, {})
    reason = guard(INVALID)
    assert reason is not None
    assert "`summary`" in reason
    assert "`assumptions`" in reason


def test_lets_a_valid_delivery_through():
    guard = RoleSchemaGuard(Delivery, {})
    assert guard(VALID) is None


def test_denies_at_most_once_per_instance_then_lets_the_invalid_shape_through():
    guard = RoleSchemaGuard(Delivery, {})
    assert guard(INVALID) is not None
    assert guard.refusals == 1
    # Cap spent: the same invalid shape now passes, same as `CheckoutPresubmit` past
    # `presubmit.REFUSALS` (the schema failure `_attempt` raises downstream is where
    # this run ends up instead, not a second denial that would only cost a turn).
    assert guard(INVALID) is None
    assert guard.refusals == 1


def test_the_guard_denies_a_mention_in_a_tracker_item_and_names_the_way_out():
    """GH-663: the denial the Tech Lead reads carries the word mention and the item form."""
    from agentic.core.process.domain import schemas

    plan = {
        "markdown": "m",
        "estimated_cost_usd": 1,
        "estimated_files": 0,
        "hand_files": 0,
        "hand_lines": 0,
        "test_lines": 0,
        "ci_required": [],
        "ci_none_reason": "The work is on the tracker.",
        "security_surfaces": [],
        "tracker_items": [{"kind": "human", "question": "ask @bob", "recommendation": "Yes."}],
    }
    reason = RoleSchemaGuard(schemas.TechPlan, {})(plan)
    assert reason is not None
    assert "mention" in reason and "{kind: human, question, recommendation}" in reason
