"""The pure rules that decide the state of `agentic/playbook` before a reflection (ADR-0043):
one case per row of each table, the ledger after a replacement and the batch keys still due.

Seam: `agentic.core.process.domain.playbook_branch`."""

from __future__ import annotations

import pytest

from agentic.core.process.domain import playbook_branch as pbr
from agentic.core.process.domain import playbook_candidates as pc

TIP = "a" * 40
SHA = "b" * 40

DEFAULT = {"ref": "origin/main", "sha": SHA, "fetch_failed": False}
STAND_IN = {"ref": "HEAD", "sha": SHA, "fetch_failed": False}


def head(tip_in_head="no", base_in_start="yes"):
    return pbr.HeadFacts(tip_in_head=tip_in_head, base_in_start=base_in_start)


def local(upstream=DEFAULT, *, tip=TIP, tip_in_start="no", pull="finished", head=None):
    return pbr.local_verdict(tip=tip, tip_in_start=tip_in_start, pull=pull, head=head, **upstream)


def reason(verdict) -> str:
    assert isinstance(verdict, pbr.Stop)
    return verdict.reason


# ---- table 1: the local branch, default known ------------------------------------------


@pytest.mark.parametrize("pull", ["open", "never", "finished", "unknown"])
def test_t1_row_1_a_tip_in_default_fast_forwards_with_no_pull_request_data(pull):
    assert local(tip_in_start="yes", pull=pull) == "fast_forward"


def test_t1_row_1_a_tip_equal_to_default_is_in_default():
    assert local(tip=SHA, tip_in_start="no", head=head(tip_in_head="yes")) == "fast_forward"


def test_t1_an_unreadable_tip_in_default_stops():
    assert "tip" in reason(local(tip_in_start="unknown", pull="open"))


def test_t1_row_2_an_undetermined_pull_request_stops():
    assert "pull request" in reason(local(pull="unknown"))


def test_t1_row_2_an_unreadable_head_stops():
    assert "head" in reason(local(head=pbr.HeadUnreadable()))


@pytest.mark.parametrize("pull", ["open", "never"])
def test_t1_row_3_an_open_or_absent_pull_request_keeps_without_asking_for_the_head(pull):
    assert local(pull=pull) == "keep"


def test_t1_a_finished_pull_request_with_an_unread_head_asks_for_it():
    assert local() == "needs_head"


def test_t1_row_4_a_tip_in_the_head_is_replaced():
    assert local(head=head(tip_in_head="yes")) == "replace"


def test_t1_row_5_a_merge_base_outside_default_is_replaced():
    assert local(head=head(base_in_start="no")) == "replace"


def test_t1_row_6_a_merge_base_in_default_is_kept_and_delivered():
    assert local(head=head(base_in_start="yes")) == "keep_and_deliver"


def test_t1_an_unreadable_tip_in_head_stops():
    assert "head" in reason(local(head=head(tip_in_head="unknown", base_in_start="no")))


def test_t1_an_unreadable_merge_base_stops():
    assert "merge base" in reason(local(head=head(base_in_start="unknown")))


# ---- table 1b: the local branch, default unknown ---------------------------------------


@pytest.mark.parametrize(
    "upstream",
    [
        STAND_IN,
        {"ref": "origin/main", "sha": SHA, "fetch_failed": True},
        {"ref": "origin/main", "sha": None, "fetch_failed": False},
    ],
)
def test_t1b_default_is_unknown_so_a_tip_in_head_is_never_fast_forwarded(upstream):
    assert local(upstream, tip_in_start="yes", pull="open") == "keep"


def test_t1b_an_undetermined_pull_request_stops():
    assert "pull request" in reason(local(STAND_IN, pull="unknown"))


@pytest.mark.parametrize("pull", ["open", "never"])
def test_t1b_an_open_or_absent_pull_request_is_kept_even_with_no_sha(pull):
    assert local({"ref": "HEAD", "sha": None, "fetch_failed": False}, pull=pull) == "keep"


def test_t1b_row_1_a_failed_fetch_stops_without_asking_for_the_head():
    upstream = {"ref": "HEAD", "sha": SHA, "fetch_failed": True}
    assert "fetch" in reason(local(upstream))


def test_t1b_row_1_no_sha_stops_with_its_own_reason_without_asking_for_the_head():
    no_sha = reason(local({"ref": "HEAD", "sha": None, "fetch_failed": False}))
    failed = reason(local({"ref": "HEAD", "sha": SHA, "fetch_failed": True}))
    assert "sha" in no_sha
    assert no_sha != failed


def test_t1b_row_2_an_unread_head_is_asked_for():
    assert local(STAND_IN) == "needs_head"


def test_t1b_row_2_an_unreadable_head_stops():
    assert "head" in reason(local(STAND_IN, tip=SHA, head=pbr.HeadUnreadable()))


def test_t1b_row_3_a_tip_equal_to_head_is_kept_though_it_is_in_the_pull_request_head():
    assert local(STAND_IN, tip=SHA, tip_in_start="yes", head=head(tip_in_head="yes")) == "keep"


def test_t1b_row_4_a_tip_behind_head_and_in_the_pull_request_head_is_replaced():
    assert local(STAND_IN, tip_in_start="yes", head=head(tip_in_head="yes")) == "replace"


def test_t1b_row_5_a_tip_behind_head_is_replaced():
    assert local(STAND_IN, tip_in_start="yes", head=head()) == "replace"


def test_t1b_row_6_a_merge_base_outside_head_is_replaced():
    assert local(STAND_IN, head=head(base_in_start="no")) == "replace"


def test_t1b_row_7_a_merge_base_in_head_is_kept_and_delivered():
    assert local(STAND_IN, head=head(base_in_start="yes")) == "keep_and_deliver"


@pytest.mark.parametrize(
    ("tip_in_start", "facts", "named"),
    [
        ("no", head(tip_in_head="unknown"), "pull request's head"),
        ("unknown", head(), "HEAD"),
        ("no", head(base_in_start="unknown"), "merge base"),
    ],
)
def test_t1b_an_unreadable_fact_a_reached_row_needs_stops(tip_in_start, facts, named):
    assert named in reason(local(STAND_IN, tip_in_start=tip_in_start, head=facts))


# ---- table 2: the remote tip -----------------------------------------------------------

REMOTE = "c" * 40


def far(upstream=DEFAULT, *, remote=REMOTE, in_tip="no", in_default="no", ahead="no", **more):
    facts = {"pull": "open", "remote_in_head": None, **more}
    return pbr.remote_verdict(
        remote=remote,
        remote_in_tip=in_tip,
        remote_in_default=in_default,
        tip_in_remote=ahead,
        **facts,
        **upstream,
    )


@pytest.mark.parametrize("pull", ["open", "never", "finished", "unknown"])
def test_t2_row_1_an_absent_remote_is_a_plain_push(pull):
    assert far(remote=None, in_tip="unknown", pull=pull) == "push"


@pytest.mark.parametrize("pull", ["open", "never", "finished", "unknown"])
def test_t2_row_1_a_remote_behind_the_tip_is_a_plain_push(pull):
    assert far(in_tip="yes", pull=pull) == "push"


def test_t2_row_2_a_remote_that_cannot_be_fetched_stops():
    assert "remote" in reason(far(in_tip="unknown", in_default="yes"))


@pytest.mark.parametrize("pull", ["open", "never", "finished", "unknown"])
def test_t2_row_3_a_remote_in_default_is_leased(pull):
    assert far(in_default="yes", pull=pull) == pbr.Lease(REMOTE)


def test_t2_row_3_a_remote_in_the_finished_head_is_leased():
    assert far(pull="finished", remote_in_head="yes") == pbr.Lease(REMOTE)


def test_t2_row_3_unknown_in_default_with_yes_in_the_head_is_leased():
    verdict = far(in_default="unknown", pull="finished", remote_in_head="yes")
    assert verdict == pbr.Lease(REMOTE)


def test_t2_row_3_unknown_in_default_with_no_in_the_head_stops():
    verdict = far(in_default="unknown", pull="finished", remote_in_head="no")
    assert "default" in reason(verdict)


@pytest.mark.parametrize("in_default", ["no", "unknown"])
def test_t2_row_3_a_finished_pull_request_with_an_unread_head_asks_for_it(in_default):
    assert far(in_default=in_default, pull="finished") == "needs_head"


@pytest.mark.parametrize("in_head", ["unknown", pbr.HeadUnreadable()])
def test_t2_row_3_an_unreadable_head_stops(in_head):
    assert "head" in reason(far(pull="finished", remote_in_head=in_head))


@pytest.mark.parametrize("pull", ["open", "never"])
def test_t2_row_3_unknown_in_default_stops_with_no_finished_pull_request(pull):
    assert "default" in reason(far(in_default="unknown", pull=pull, ahead="yes"))


@pytest.mark.parametrize("in_default", ["yes", "unknown"])
def test_t2_a_default_not_known_is_never_a_lease_and_never_stops(in_default):
    verdict = far(STAND_IN, in_default=in_default, ahead="yes")
    assert verdict == "fast_forward_then_push"


def test_t2_row_4_a_remote_ahead_with_an_open_pull_request_fast_forwards():
    assert far(ahead="yes") == "fast_forward_then_push"


def test_t2_row_5_a_diverged_remote_with_an_open_pull_request_merges():
    assert far(ahead="no") == "merge_then_push"


def test_t2_an_open_pull_request_that_cannot_tell_ahead_from_diverged_stops():
    assert "ahead" in reason(far(ahead="unknown"))


@pytest.mark.parametrize("ahead", ["yes", "no", "unknown"])
@pytest.mark.parametrize(("pull", "in_head"), [("never", None), ("finished", "no")])
def test_t2_row_6_ahead_or_diverged_with_no_open_pull_request_stops(pull, in_head, ahead):
    verdict = far(pull=pull, remote_in_head=in_head, ahead=ahead)
    assert "no open pull request" in reason(verdict)


def test_t2_an_undetermined_pull_request_stops_when_the_row_reached_needs_it():
    assert "pull request" in reason(far(pull="unknown", ahead="yes"))


# ---- table 3: delivery -----------------------------------------------------------------


def deliver(*, remote=REMOTE, pull="open", sha=SHA, contained="no"):
    return pbr.delivery(tip=TIP, remote=remote, pull=pull, sha=sha, tip_in_start=contained)


@pytest.mark.parametrize("remote", [REMOTE, None])
def test_t3_row_1_an_open_pull_request_with_other_tips_pushes_and_updates_the_body(remote):
    assert deliver(remote=remote, contained="unknown") == pbr.Delivery(True, "update_body")


def test_t3_row_2_an_open_pull_request_with_equal_tips_does_nothing():
    assert deliver(remote=TIP) == pbr.Delivery(False, "nothing")


@pytest.mark.parametrize("pull", ["never", "finished"])
def test_t3_row_3_a_contained_tip_with_no_open_pull_request_delivers_nothing(pull):
    assert deliver(pull=pull, contained="yes") == pbr.Delivery(False, "nothing")


@pytest.mark.parametrize("remote", [REMOTE, None])
def test_t3_row_4_an_undelivered_tip_is_pushed_and_opened(remote):
    assert deliver(remote=remote, pull="finished") == pbr.Delivery(True, "open")


def test_t3_row_5_an_undelivered_tip_already_pushed_is_only_opened():
    assert deliver(remote=TIP, pull="never") == pbr.Delivery(False, "open")


def test_t3_an_unreadable_containment_stops_with_no_open_pull_request():
    assert "start point" in reason(deliver(pull="never", contained="unknown"))


@pytest.mark.parametrize("contained", ["yes", "unknown"])
def test_t3_with_no_sha_the_tip_counts_as_not_contained(contained):
    verdict = deliver(pull="never", sha=None, contained=contained)
    assert verdict == pbr.Delivery(True, "open")


def test_t3_an_undetermined_pull_request_stops():
    assert "pull request" in reason(deliver(pull="unknown", contained="yes"))


# ---- the ledger after a replacement -----------------------------------------------------

DONE = pc.Entry(cost_usd=1.0)
WAITING = pc.Entry(cost_usd=0.5, attempts=1)


def ledger(entries: dict[str, pc.Entry]) -> pc.Ledger:
    return pc.Ledger(tasks=entries)


def rebuild(*, new_tip=None, finished=None, main=None, blocks=None, archived=None):
    records = [pc.Candidate("MERGED", "", pc.Record(blocks or {}))]
    return pbr.rebuild_ledger(
        new_tip=new_tip or pc.Ledger(),
        finished_head=finished or pc.Ledger(),
        main_head=main or pc.Ledger(),
        candidates=records,
        archived=archived or pc.Ledger(),
    )


def test_a_published_done_entry_beats_a_local_waiting_one():
    result, omitted = rebuild(main=ledger({"GH-1": DONE}), archived=ledger({"GH-1": WAITING}))
    assert result.tasks == {"GH-1@review": DONE}
    assert omitted == ()


def test_the_published_sources_are_read_in_order_new_tip_head_main():
    newest = pc.Entry(cost_usd=3.0)
    result, _ = rebuild(
        new_tip=ledger({"GH-1": newest}), finished=ledger({"GH-1": DONE, "GH-2": DONE})
    )
    assert result.tasks == {"GH-1@review": newest, "GH-2@review": DONE}


def test_a_local_waiting_entry_survives_when_nothing_published_is_done():
    result, omitted = rebuild(archived=ledger({"GH-1": WAITING}))
    assert result.tasks == {"GH-1@review": WAITING}
    assert omitted == ()


def test_a_local_done_entry_with_only_a_published_waiting_one_is_omitted():
    result, omitted = rebuild(main=ledger({"GH-1": WAITING}), archived=ledger({"GH-1": DONE}))
    assert result.tasks == {"GH-1@review": WAITING}
    assert omitted == ("GH-1@review",)


def test_a_local_done_entry_published_nowhere_is_omitted():
    result, omitted = rebuild(archived=ledger({"GH-1": DONE}))
    assert result.tasks == {}
    assert omitted == ("GH-1@review",)


def test_a_key_known_only_from_a_block_takes_the_local_entry():
    full = pc.Entry(cost_usd=2.0, applied=({"op": "add"},), decisions=2)
    result, omitted = rebuild(blocks={"GH-1": 2.0}, archived=ledger({"GH-1": full}))
    assert result.tasks == {"GH-1@review": full}
    assert omitted == ()


def test_a_key_known_only_from_a_block_keeps_it_over_a_local_waiting_entry():
    result, omitted = rebuild(blocks={"GH-1": 2.0}, archived=ledger({"GH-1": WAITING}))
    assert result.tasks == {"GH-1@review": pc.Entry(cost_usd=2.0)}
    assert omitted == ()


@pytest.mark.parametrize("attempts", [0, 1])
def test_more_decisions_read_locally_is_omitted(attempts):
    held = pc.Entry(cost_usd=1.0, attempts=attempts, decisions=1)
    result, omitted = rebuild(
        main=ledger({"GH-1@decision": held}),
        archived=ledger({"GH-1@decision": pc.Entry(cost_usd=1.0, decisions=2)}),
    )
    assert result.tasks == {"GH-1@decision": held}
    assert omitted == ("GH-1@decision",)


@pytest.mark.parametrize("local_entry", [DONE, WAITING, pc.Entry(failed="boom")])
def test_an_entry_held_at_the_tip_is_never_omitted(local_entry):
    result, omitted = rebuild(
        new_tip=ledger({"GH-1": DONE}), archived=ledger({"GH-1": local_entry})
    )
    assert result.tasks == {"GH-1@review": DONE}
    assert omitted == ()


def test_a_waiting_entry_held_at_the_tip_stays_held():
    result, _ = rebuild(new_tip=ledger({"GH-1": WAITING}))
    assert result.tasks == {"GH-1@review": WAITING}


def test_a_clamped_waiting_entry_with_no_published_one_carries_no_decisions_and_is_omitted():
    local_entry = pc.Entry(cost_usd=0.7, attempts=2, decisions=2, applied=({"op": "add"},))
    result, omitted = rebuild(archived=ledger({"GH-1@decision": local_entry}))
    assert result.tasks == {"GH-1@decision": pc.Entry(cost_usd=0.7, attempts=2)}
    assert omitted == ("GH-1@decision",)


def test_a_clamped_waiting_entry_keeps_the_published_applied_and_decisions():
    published = pc.Entry(cost_usd=0.1, attempts=1, decisions=1, applied=({"op": "add"},))
    result, omitted = rebuild(
        main=ledger({"GH-1@decision": published}),
        archived=ledger({"GH-1@decision": pc.Entry(cost_usd=0.7, attempts=2, decisions=2)}),
    )
    carried = pc.Entry(cost_usd=0.7, attempts=2, decisions=1, applied=({"op": "add"},))
    assert result.tasks == {"GH-1@decision": carried}
    assert omitted == ("GH-1@decision",)


def test_the_counters_come_only_from_published_sources():
    published = pc.Ledger("2026-10-01", {}, summaries=1, summarised=10)
    local_ledger = pc.Ledger("2026-09-01", {}, summaries=9, summarised=90)
    result, _ = rebuild(main=published, archived=local_ledger)
    assert (result.started_at, result.summaries, result.summarised) == ("2026-10-01", 1, 10)


# ---- the batch still due ---------------------------------------------------------------


@pytest.mark.parametrize("spelling", ["GH-1", "GH-1@review"])
def test_a_review_key_drops_when_done_in_either_spelling(spelling):
    batch = [("GH-1", 0), ("GH-1@review", 0), ("GH-2", 0)]
    assert pbr.keys_still_due(batch, ledger({spelling: DONE})) == ["GH-2"]


def test_a_key_that_waits_for_a_retry_is_still_due():
    assert pbr.keys_still_due([("GH-1", 0)], ledger({"GH-1": WAITING})) == ["GH-1"]


def test_the_batch_never_gains_a_key():
    assert pbr.keys_still_due([], ledger({"GH-1": DONE})) == []


@pytest.mark.parametrize(("count", "due"), [(1, []), (2, []), (3, ["GH-1@decision"])])
def test_a_done_decision_key_drops_only_when_its_decisions_are_covered(count, due):
    held = ledger({"GH-1@decision": pc.Entry(decisions=2)})
    assert pbr.keys_still_due([("GH-1@decision", count)], held) == due


def test_a_done_review_key_does_not_drop_the_decision_key():
    batch = [("GH-1@decision", 0)]
    held = ledger({"GH-1@review": DONE})
    assert pbr.keys_still_due(batch, held) == ["GH-1@decision"]
