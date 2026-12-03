"""GH-1322: `pull_memo`, the pull request reads a poller keeps between rounds, validated against
the round's listing of open pull requests. Seam: `advanced`, `served`, `store`, `prune`,
`CLOSED_TTL_ROUNDS`."""

from __future__ import annotations

from dataclasses import fields
from typing import Literal

from agentic.core.process.application.ports import (
    Mergeable,
    OpenPullRequestRow,
    OpenPullRequests,
)
from agentic.core.process.domain import pull_memo as pm
from agentic.core.process.domain.pull_memo import CLOSED_TTL_ROUNDS, PullMemo
from agentic.core.process.domain.task import PullRequest, PullRequestCommit

URL = "https://github.com/o/r/pull/7"
OTHER_URL = "https://github.com/o/r/pull/8"
COMMIT = PullRequestCommit(("a@b.c",), "work", 3, 1, 1)


def pr(state: Literal["OPEN", "MERGED", "CLOSED"] = "OPEN", head: str | None = "h1") -> PullRequest:
    merged = state == "MERGED"
    return PullRequest(
        state=state,
        created_at="2026-12-01T00:00:00Z",
        merged_at="2026-12-01T01:00:00Z" if merged else None,
        commits=(COMMIT,),
        merge_commit="m1" if merged else None,
        head_oid=head,
        mergeable="MERGEABLE",
        base_oid="b-live",
    )


def row(
    url: str = URL,
    number: int = 7,
    updated: str = "u1",
    head: str = "h1",
    mergeable: Mergeable | None = "UNKNOWN",
    base_oid: str = "b-row",
) -> OpenPullRequestRow:
    return OpenPullRequestRow(
        number=number,
        url=url,
        updated_at=updated,
        head_oid=head,
        base_ref="master",
        base_oid=base_oid,
        mergeable=mergeable,
    )


def listing(*rows: OpenPullRequestRow) -> OpenPullRequests:
    return OpenPullRequests(rows=rows)


def stored_open() -> PullMemo:
    memo = PullMemo()
    pm.store(memo, URL, pr(), row())
    return memo


def test_an_open_read_is_served_against_the_row_with_the_rows_mergeable_and_base_oid():
    served = pm.served(stored_open(), URL, listing(row(mergeable="CONFLICTING", base_oid="b-new")))
    assert served is not None
    assert (served.mergeable, served.base_oid) == ("CONFLICTING", "b-new")
    assert (served.state, served.head_oid, served.commits) == ("OPEN", "h1", (COMMIT,))


def test_mergeable_and_base_oid_of_the_live_read_are_never_kept():
    served = pm.served(stored_open(), URL, listing(row(mergeable=None, base_oid="b-row")))
    assert served is not None
    assert (served.mergeable, served.base_oid) == (None, "b-row")


def test_an_open_entry_is_read_live_without_a_listing():
    assert pm.served(stored_open(), URL, None) is None


def test_an_open_entry_is_read_live_when_no_row_names_it():
    assert pm.served(stored_open(), URL, listing()) is None
    assert pm.served(stored_open(), URL, listing(row(url=OTHER_URL, number=8))) is None


def test_an_open_entry_is_not_served_by_a_row_with_the_same_number_and_another_url():
    other = row(url="https://github.com/p/q/pull/7")
    assert pm.served(stored_open(), URL, listing(other)) is None


def test_an_open_entry_is_read_live_when_updated_at_or_head_oid_moved():
    assert pm.served(stored_open(), URL, listing(row(updated="u2"))) is None
    assert pm.served(stored_open(), URL, listing(row(head="h2"))) is None


def test_an_open_read_whose_head_differs_from_the_row_is_not_stored():
    memo = PullMemo()
    pm.store(memo, URL, pr(head="h0"), row(head="h1"))
    assert memo.entries == {}


def test_an_open_read_without_a_row_or_without_a_head_is_not_stored():
    memo = PullMemo()
    pm.store(memo, URL, pr(), None)
    pm.store(memo, URL, pr(head=None), row(head=""))
    assert memo.entries == {}


def test_a_failed_read_is_not_stored_and_leaves_the_entry():
    memo = stored_open()
    before = dict(memo.entries)
    pm.store(memo, URL, None, row())
    assert memo.entries == before
    empty = PullMemo()
    pm.store(empty, URL, None, row())
    assert empty.entries == {}


def test_an_unparseable_reference_is_never_stored_nor_served():
    memo = PullMemo()
    pm.store(memo, "not-a-pull-request", pr("MERGED"), None)
    assert memo.entries == {}
    memo.entries["not-a-pull-request"] = pm.Entry(None, 0, "MERGED", "t", None, None, "h", ())
    assert pm.served(memo, "not-a-pull-request", listing()) is None


def test_merged_is_served_with_no_age_bound_against_a_complete_listing_that_omits_it():
    memo = PullMemo()
    pm.store(memo, URL, pr("MERGED"), None)
    for _ in range(CLOSED_TTL_ROUNDS * 5):
        pm.advanced(memo)
    served = pm.served(memo, URL, listing(row(url=OTHER_URL, number=8)))
    assert served is not None
    assert (served.state, served.merge_commit, served.mergeable, served.base_oid) == (
        "MERGED",
        "m1",
        None,
        None,
    )


def test_a_terminal_entry_is_read_live_without_a_complete_listing():
    memo = PullMemo()
    pm.store(memo, URL, pr("MERGED"), None)
    pm.store(memo, OTHER_URL, pr("CLOSED"), None)
    assert pm.served(memo, URL, None) is None
    assert pm.served(memo, OTHER_URL, None) is None


def test_closed_is_served_for_the_ttl_and_then_read_live():
    memo = PullMemo()
    pm.store(memo, URL, pr("CLOSED"), None)
    for _ in range(CLOSED_TTL_ROUNDS - 1):
        pm.advanced(memo)
    assert pm.served(memo, URL, listing()) is not None
    pm.advanced(memo)
    assert pm.served(memo, URL, listing()) is None


def test_a_row_naming_the_reference_by_url_or_by_number_drops_a_terminal_entry():
    for naming in (row(), row(url="https://github.com/p/q/pull/7")):
        memo = PullMemo()
        pm.store(memo, URL, pr("CLOSED"), None)
        assert pm.served(memo, URL, listing(naming)) is None
        assert memo.entries == {}


def test_a_listing_that_names_it_never_serves_a_merged_entry():
    memo = PullMemo()
    pm.store(memo, URL, pr("MERGED"), None)
    assert pm.served(memo, URL, listing(row())) is None
    assert URL not in memo.entries


def test_advanced_counts_rounds_and_a_store_records_its_round():
    memo = PullMemo()
    pm.advanced(memo)
    pm.advanced(memo)
    pm.store(memo, URL, pr("CLOSED"), None)
    assert (memo.round, memo.entries[URL].at_round) == (2, 2)


def test_prune_keeps_only_the_references_seen_in_the_round():
    memo = PullMemo()
    pm.store(memo, URL, pr("MERGED"), None)
    pm.store(memo, OTHER_URL, pr("CLOSED"), None)
    pm.prune(memo, [OTHER_URL, "https://github.com/o/r/pull/9"])
    assert set(memo.entries) == {OTHER_URL}


def test_the_entry_and_the_listing_partition_the_fields_of_a_pull_request():
    stored = {f.name for f in fields(pm.Entry)} - {"updated_at", "at_round"}
    assert stored | {"mergeable", "base_oid"} == {f.name for f in fields(PullRequest)}
    assert stored & {"mergeable", "base_oid"} == set()
