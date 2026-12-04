"""The schema every role sends the model stays byte for byte what it was when this fixture was
committed (GH-1357 part 1): adding a design question to the UI Designer's schema must not touch
any existing role's entry. The fixture changes only on purpose; a pydantic upgrade that renders a
schema differently turns this red on purpose."""

import json
from pathlib import Path

import pytest

from agentic.core.process.domain import schemas
from agentic.core.process.domain.roles import ROLES

GOLDEN = Path(__file__).parent / "fixtures" / "role_schemas_golden.json"
VOCAB = {"touches_ui": "a", "touches_copy": "b"}
SLUGS = sorted({role.slug for role in ROLES})


def test_the_golden_covers_exactly_the_roles():
    assert set(json.loads(GOLDEN.read_text())) == set(SLUGS)


@pytest.mark.parametrize("slug", SLUGS)
def test_the_live_schema_equals_the_golden(slug):
    role = next(r for r in ROLES if r.slug == slug)
    live = json.dumps(
        schemas.json_schema(role.schema, VOCAB), sort_keys=True, separators=(",", ":")
    )
    assert live == json.loads(GOLDEN.read_text())[slug]
