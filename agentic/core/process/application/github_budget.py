"""`budget_for`: the GitHub account's budget, read through the shared store at most once a
minute (GH-1071). `fence` is the one reader of the budget that stops work: `deliver` and
`split` call it before their first GitHub write (GH-1134).

Nothing is caught here: the store and the account key already guarantee that nothing they
raise gets past them. `read` must not raise either -- it returns `None` for anything it could
not read; whoever wires `gh api rate_limit` wraps the call so a failure becomes `None`."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from ..domain.github_budget import UNKNOWN, Budget, Resource, Wait, budget_from, can_start, is_fresh
from .ports import BudgetStore, Ports, TrackerRateLimited


def budget_for(
    store: BudgetStore,
    key: str | None,
    read: Callable[[], object | None],
    now: datetime,
) -> Budget:
    """The budget of account `key`: the stored one while it is fresh, else the one `read`
    returns, when this call wins the claim. A claim already taken within the minute, an
    unreadable result or a result that states no resource leaves the stored budget (or
    `UNKNOWN`) as the answer, and the spent claim keeps the next call from reading."""
    if key is None:
        return UNKNOWN
    stored = store.load(key)
    if stored is not None and is_fresh(stored, now):
        return stored
    claim = store.claim(key, now)
    if claim is None:
        return UNKNOWN if stored is None else stored
    raw = read()
    if raw is None:
        return UNKNOWN
    budget = budget_from(raw, now)
    if all(resource is None for resource in budget.resources.values()):
        return UNKNOWN
    store.put(key, claim, budget)
    return budget


def fence(ports: Ports, needed: Mapping[Resource, int]) -> None:
    """Stop before a first GitHub write the account cannot finish: with no budget port, or a
    budget unknown, expired or enough, it returns; on a `Wait` it raises `TrackerRateLimited`
    carrying the reset, which the caller ends in the `github_rate_limit` pause. The instant is
    `ports.now()`, the only clock, read once."""
    if ports.github_budget is None:
        return
    now = datetime.fromisoformat(ports.now()).astimezone(UTC)
    verdict = can_start(ports.github_budget.current(), needed, now)
    if isinstance(verdict, Wait):
        raise TrackerRateLimited(
            f"github budget short for {verdict.resource}", resets_at=verdict.resets_at
        )
