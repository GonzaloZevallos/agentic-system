"""The issue-read cache's way back to an `IssueState` (GH-1239). It lives here, not in the
domain, because `IssueState` is the application's type."""

from __future__ import annotations

from ..domain.issue_cache import IssueCacheEntry
from .ports import IssueState


def state_of(entry: IssueCacheEntry) -> IssueState:
    """The read a cache entry stands for: an OPEN issue with no state reason and no closing
    merge commit, as only OPEN issues are cached."""
    return IssueState("OPEN", "", entry.blocked_by, None, entry.labels, entry.body_blocked_by)
