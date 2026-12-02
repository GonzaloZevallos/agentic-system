"""The page reader of the paged open pull request listing (`Tracker.open_pull_requests`).

`read_page` is pure: one GraphQL answer in, its rows and the next cursor out, or `None` for
anything it cannot read. It narrows with `isinstance` only and never reads an error message
(ADR-0029): a non-empty `errors` field is enough to refuse the page."""

from __future__ import annotations

from collections.abc import Mapping

from ...application.ports import Mergeable, OpenPullRequestRow

OPEN_PR_PAGES = 5
"""The most pages one listing reads; a listing that still has a next page after them is cut."""

OPEN_PULL_REQUESTS_QUERY = """
query($owner: String!, $repo: String!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequests(
      states: OPEN
      first: 100
      after: $cursor
      orderBy: {field: CREATED_AT, direction: ASC}
    ) {
      nodes {
        number
        url
        updatedAt
        headRefOid
        baseRefName
        baseRefOid
        mergeable
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _row(node: object, mergeable: Mapping[object, Mergeable]) -> OpenPullRequestRow | None:
    if not isinstance(node, dict):
        return None
    number = node.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return None
    url = _text(node.get("url"))
    updated_at = _text(node.get("updatedAt"))
    head_oid = _text(node.get("headRefOid"))
    base_ref = _text(node.get("baseRefName"))
    base_oid = _text(node.get("baseRefOid"))
    if (
        url is None
        or updated_at is None
        or head_oid is None
        or base_ref is None
        or base_oid is None
    ):
        return None
    raw = node.get("mergeable")
    return OpenPullRequestRow(
        number=number,
        url=url,
        updated_at=updated_at,
        head_oid=head_oid,
        base_ref=base_ref,
        base_oid=base_oid,
        mergeable=mergeable.get(raw) if isinstance(raw, str) else None,
    )


def read_page(
    doc: object, mergeable: Mapping[object, Mergeable]
) -> tuple[tuple[OpenPullRequestRow, ...], str | None] | None:
    """The rows of one page and the cursor of the next (`None` on the last page), or `None`
    when the page is not fully readable: a short list is never returned."""
    if not isinstance(doc, dict) or doc.get("errors"):
        return None
    data = doc.get("data")
    repository = data.get("repository") if isinstance(data, dict) else None
    pulls = repository.get("pullRequests") if isinstance(repository, dict) else None
    if not isinstance(pulls, dict):
        return None
    nodes = pulls.get("nodes")
    info = pulls.get("pageInfo")
    if not isinstance(nodes, list) or not isinstance(info, dict):
        return None
    has_next = info.get("hasNextPage")
    if not isinstance(has_next, bool):
        return None
    cursor = _text(info.get("endCursor"))
    if has_next and cursor is None:
        return None
    rows: list[OpenPullRequestRow] = []
    for node in nodes:
        row = _row(node, mergeable)
        if row is None:
            return None
        rows.append(row)
    return tuple(rows), cursor if has_next else None
