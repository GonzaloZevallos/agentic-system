"""`split_sweep.repoint_dependents` (GH-619): the dependents of a split task are re-read,
re-pointed to the last part(s) and told so, once; the parts and the task's own issue are
never edited; a rewrite that breaks the post-condition writes nothing."""

import pytest

from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.application import poll, split_sweep
from agentic.core.process.application.ports import (
    GitError,
    IssueState,
    TrackerRateLimited,
    TrackerUnreachable,
)
from agentic.core.process.application.split_sweep import RepointResult, repoint_dependents
from agentic.core.process.domain import carve_out, rules
from agentic.core.process.domain.landing import IssueRef
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryInbox, memory_ports

URL = "https://github.com/o/r/issues/{}"


def ports_with(**bodies):
    """Ports whose inbox holds issues by number, the tracker writing through to it."""
    ports = memory_ports(
        inbox=MemoryInbox(
            **{n: {"id": f"GH-{n}", "title": "t", "description": b} for n, b in bodies.items()}
        )
    )
    ports.tracker.inbox = ports.inbox
    return ports


def refs_of(ports):
    return [IssueRef(URL.format(n), "t", i["description"]) for n, i in ports.inbox.issues.items()]


def test_a_dependent_is_edited_once_and_told_and_a_second_pass_finds_nothing():
    ports = ports_with(**{"7": "Blocked by: #5, #6\n\nbody"})
    result = repoint_dependents(ports, 5, [9], refs_of(ports), {5})

    assert result == RepointResult(considered=1, changed=1, failed=0) and result.complete
    assert ports.tracker.updated_bodies == [(7, "Blocked by: #9, #6\n\nbody")]
    ((ref, text),) = ports.tracker.commented_issues
    assert ref == URL.format(7) and "#5" in text and "#9" in text

    again = repoint_dependents(ports, 5, [9], refs_of(ports), {5})
    assert again == RepointResult() and len(ports.tracker.updated_bodies) == 1


def test_a_part_and_the_tasks_own_issue_are_never_edited():
    ports = ports_with(**{"5": "Blocked by: #5", "9": "Blocked by: #5", "7": "Blocked by: #5"})
    result = repoint_dependents(ports, 5, [9], refs_of(ports), {5, 9})

    assert result.changed == 1 and [n for n, _ in ports.tracker.updated_bodies] == [7]


def test_a_dependent_that_is_a_part_of_another_split_keeps_its_marker_bytes():
    marker = rules.split_marker("GH-40", 2, 1)
    body = f"Blocked by: #5\r\n\r\nPart 2.\r\n{marker}\r\n"
    ports = ports_with(**{"7": body})
    repoint_dependents(ports, 5, [9], refs_of(ports), {5})

    ((_, written),) = ports.tracker.updated_bodies
    assert written == body.replace("#5", "#9") and rules.split_part_of(written) == ("GH-40", 2, 1)


def broken_rewrite(body, parent, targets):
    """A rewrite that also changes a fenced line: the post-condition must refuse it."""
    return body.replace(f"#{parent}", f"#{targets[0]}")


def test_a_rewrite_that_touches_more_than_the_blocked_by_line_writes_nothing():
    ports = ports_with(**{"7": "Blocked by: #5\n\n```\nsee #5\n```"})
    result = repoint_dependents(ports, 5, [9], refs_of(ports), {5}, rewrite=broken_rewrite)

    assert result == RepointResult(considered=1, changed=0, failed=1) and not result.complete
    assert ports.tracker.updated_bodies == [] and ports.tracker.commented_issues == []


def test_a_rewrite_that_changes_the_blockers_wrongly_writes_nothing():
    ports = ports_with(**{"7": "Blocked by: #5, #6"})
    result = repoint_dependents(
        ports, 5, [9], refs_of(ports), {5}, rewrite=lambda body, p, t: "Blocked by: #9"
    )

    assert result.failed == 1 and ports.tracker.updated_bodies == []


def test_a_failed_read_edit_or_comment_counts_failed_and_the_others_go_on():
    ports = ports_with(**{"7": "Blocked by: #5", "8": "Blocked by: #5", "10": "Blocked by: #5"})
    ports.inbox.task_errors = {7}
    ports.tracker.body_errors = {8}
    result = repoint_dependents(ports, 5, [9], refs_of(ports), {5})
    assert result == RepointResult(considered=3, changed=1, failed=2)

    quiet = ports_with(**{"7": "Blocked by: #5"})
    quiet.tracker.comment_on_issue_fails_on = {0}
    assert repoint_dependents(quiet, 5, [9], refs_of(quiet), {5}).failed == 1
    assert len(quiet.tracker.updated_bodies) == 1


def test_the_post_condition_rejects_a_fenced_line_changed_and_accepts_the_blocked_by_line():
    assert not rules.repoint_confined("```\nBlocked by: #5\n```", "```\nBlocked by: #9\n```", 5)
    assert not rules.repoint_confined("a\nBlocked by: #6", "a\nBlocked by: #9", 5)
    assert not rules.repoint_confined("Blocked by: #5", "Blocked by: #9\nextra", 5)
    assert rules.repoint_confined("a\r\nBlocked by: #5\r\n", "a\r\nBlocked by: #9\r\n", 5)


def test_split_repointed_at_round_trips_through_record_closure_load_and_the_queue(tmp_path):
    """The key a split document gets from the sweep is read back by the next round's queue."""
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save({"id": "GH-5", "title": "t", "description": "d", "status": "split"})
    ports = memory_ports(documents=documents)
    ports.tracker._queue = [5]
    assert "split_repointed_at" not in poll.queue_documents(ports)[5]

    documents.record_closure("GH-5", {"split_repointed_at": "2026-11-13T10:00:00+00:00"})

    assert documents.load("GH-5")["split_repointed_at"] == "2026-11-13T10:00:00+00:00"
    assert poll.queue_documents(ports)[5]["split_repointed_at"] == "2026-11-13T10:00:00+00:00"


# --- the sweep (GH-619 part 2) -------------------------------------------------------

PARTS = [
    {"title": "a", "body": "a", "depends_on": []},
    {"title": "b", "body": "b", "depends_on": [1]},
]


def split_state(task_id="GH-5", first=8, **more):
    """A split parent as an old document holds it: no depth on the parts, checklist posted."""
    return {
        "id": task_id,
        "title": "t",
        "description": "d",
        "status": "split",
        "parts": PARTS,
        "split_issues": {"1": URL.format(first), "2": URL.format(first + 1)},
        "tracker_checklist_posted": {"at": "t", "hash": "h"},
        **more,
    }


def sweep_ports(*states, **bodies):
    ports = ports_with(**bodies)
    ports.inbox.refs = refs_of(ports)
    for state in states:
        ports.documents.save(state)
    ports.tracker._queue = [int(s["id"][3:]) for s in states]
    return ports


def queued(ports):
    return poll.queue_documents(ports)


class CountingInbox(MemoryInbox):
    def __init__(self, **issues):
        super().__init__(**issues)
        self.task_calls = []
        self.task_error = None

    def task(self, number):
        self.task_calls.append(number)
        if self.task_error is not None:
            raise self.task_error
        return super().task(number)


def counting_ports(*states, **bodies):
    ports = memory_ports(
        inbox=CountingInbox(
            **{n: {"id": f"GH-{n}", "title": "t", "description": b} for n, b in bodies.items()}
        )
    )
    ports.tracker.inbox = ports.inbox
    ports.inbox.refs = refs_of(ports)
    for state in states:
        ports.documents.save(state)
    ports.tracker._queue = [int(s["id"][3:]) for s in states]
    return ports


def test_an_old_split_gets_its_dependent_re_pointed_once_and_recorded():
    ports = sweep_ports(split_state(), **{"7": "Blocked by: #5\n\nbody"})

    lines = split_sweep.sweep(ports, queued(ports))

    assert lines == ["agentic: split: GH-5: 1 dependents re-pointed"]
    assert ports.tracker.updated_bodies == [(7, "Blocked by: #9\n\nbody")]
    assert len(ports.tracker.commented_issues) == 1
    assert ports.documents.load("GH-5")["split_repointed_at"]

    ports.inbox.refs_calls = 0
    calls = len(ports.tracker.updated_bodies) + ports.tracker.comment_on_issue_calls
    assert split_sweep.sweep(ports, queued(ports)) == []
    assert ports.inbox.refs_calls == 0
    assert len(ports.tracker.updated_bodies) + ports.tracker.comment_on_issue_calls == calls


def test_a_cut_split_and_an_unparseable_url_are_skipped_without_a_record():
    cut = split_state("GH-5", split_issues={"1": URL.format(8)})
    bad = split_state("GH-6", first=20, split_issues={"1": "nope", "2": URL.format(21)})
    ports = sweep_ports(cut, bad, **{"7": "Blocked by: #5, #6"})

    assert split_sweep.repoint_targets(cut) is None and split_sweep.repoint_targets(bad) is None
    assert split_sweep.sweep(ports, queued(ports)) == []
    assert ports.inbox.refs_calls == 0 and ports.tracker.updated_bodies == []
    assert "split_repointed_at" not in ports.documents.load("GH-5")


def test_repoint_targets_are_the_last_parts_and_every_part_is_excluded():
    assert split_sweep.repoint_targets(split_state()) == ([9], {8, 9})


def test_a_rate_limit_on_the_first_dependent_stops_the_round_with_no_record():
    ports = counting_ports(
        split_state("GH-5", first=8),
        split_state("GH-6", first=20),
        **{"7": "Blocked by: #5", "11": "Blocked by: #6"},
    )
    ports.inbox.task_error = TrackerRateLimited("rate limited")

    assert split_sweep.sweep(ports, queued(ports)) == []
    assert ports.inbox.task_calls == [7]
    assert ports.tracker.updated_bodies == []
    assert "split_repointed_at" not in ports.documents.load("GH-5")
    assert "split_repointed_at" not in ports.documents.load("GH-6")

    shown = split_sweep.sweep(ports, queued(ports), report_failures=True)
    assert shown == ["agentic: split: re-point skipped: TrackerRateLimited"]


def test_a_rate_limit_on_the_shared_list_read_stops_the_round():
    ports = sweep_ports(split_state(), **{"7": "Blocked by: #5"})
    ports.inbox.refs_error = TrackerRateLimited("rate limited")

    assert split_sweep.sweep(ports, queued(ports)) == []
    assert split_sweep.sweep(ports, queued(ports), report_failures=True) == [
        "agentic: split: re-point skipped: TrackerRateLimited"
    ]
    assert ports.tracker.updated_bodies == [] and ports.inbox.refs_calls == 2
    assert "split_repointed_at" not in ports.documents.load("GH-5")


def test_a_plain_failure_leaves_the_parent_without_a_record_and_the_next_round_finishes():
    ports = sweep_ports(split_state(), **{"7": "Blocked by: #5"})
    ports.tracker.body_errors = {7}

    assert split_sweep.sweep(ports, queued(ports), report_failures=True) == [
        "agentic: split: GH-5: re-point unfinished"
    ]
    assert "split_repointed_at" not in ports.documents.load("GH-5")

    ports.tracker.body_errors = set()
    assert split_sweep.sweep(ports, queued(ports)) == [
        "agentic: split: GH-5: 1 dependents re-pointed"
    ]
    assert ports.documents.load("GH-5")["split_repointed_at"]


def test_an_ambiguous_write_posts_no_second_comment_and_the_next_sweep_records():
    ports = sweep_ports(split_state(), **{"7": "Blocked by: #5"})
    write = ports.tracker.update_issue_body

    def lost_answer(number, body):
        write(number, body)
        raise TrackerUnreachable("response lost")

    ports.tracker.update_issue_body = lost_answer
    assert split_sweep.sweep(ports, queued(ports)) == []
    assert "split_repointed_at" not in ports.documents.load("GH-5")

    ports.tracker.update_issue_body = write
    split_sweep.sweep(ports, queued(ports))
    assert (
        ports.tracker.commented_issues == [] and ports.documents.load("GH-5")["split_repointed_at"]
    )
    assert len(ports.tracker.updated_bodies) == 1


def test_a_split_that_never_had_dependents_is_recorded_without_a_line():
    ports = sweep_ports(split_state(), **{"7": "Blocked by: #2"})

    assert split_sweep.sweep(ports, queued(ports)) == []
    assert ports.documents.load("GH-5")["split_repointed_at"]


# --- the close and the escalation (GH-619 part 3) -------------------------------------

COMPLETED = IssueState("CLOSED", "COMPLETED", None, None, ())
NOT_PLANNED = IssueState("CLOSED", "NOT_PLANNED", None, None, ())
OPEN = IssueState("OPEN", "", None, None, ())


def resolved(number):
    return "resolved"


def close_ports(*states, parts=(COMPLETED, COMPLETED), first=8, **bodies):
    """Split parents in the queue, their parts (issues `first`, `first + 1`) scripted by state."""
    ports = sweep_ports(*states, **bodies)
    for offset, part in enumerate(parts):
        ports.tracker.states[first + offset] = part
    return ports


def judge(ports, verdict=resolved, **more):
    return split_sweep.sweep(ports, queued(ports), verdict=verdict, **more)


def test_split_parent_state_is_abandoned_for_a_not_planned_part_whose_verdict_is_resolved():
    assert rules.split_parent_state([("CLOSED", "NOT_PLANNED", "resolved")]) == "abandoned"
    assert (
        rules.split_parent_state(
            [("CLOSED", "COMPLETED", "resolved"), ("CLOSED", "NOT_PLANNED", "resolved")]
        )
        == "abandoned"
    )


def test_an_old_split_with_all_parts_merged_is_re_pointed_recorded_then_closed_with_its_comment():
    ports = close_ports(split_state(), **{"7": "Blocked by: #5\n\nbody"})
    ports.documents.save({"id": "GH-8", "pull_request": "https://github.com/o/r/pull/80"})
    ports.documents.save({"id": "GH-9", "status": "split", "title": "t", "description": "d"})
    order = []
    close = ports.tracker.close_issue

    def checked_close(task_id, *, comment=None):
        order.append("split_closed_at" in ports.documents.load(task_id))
        close(task_id, comment=comment)

    ports.tracker.close_issue = checked_close

    lines = judge(ports)

    assert lines == [
        "agentic: split: GH-5: 1 dependents re-pointed",
        "agentic: split: GH-5: parent closed",
    ]
    assert ports.tracker.updated_bodies == [(7, "Blocked by: #9\n\nbody")]
    assert order == [True] and ports.tracker.closed_issues == ["GH-5"]
    comment = ports.tracker.close_comments["GH-5"]
    assert "#8: https://github.com/o/r/pull/80" in comment and "#9: split again (see #9)" in comment

    # the parent is gone from the queue on the next round: nothing is called at all
    ports.tracker._queue = []
    ports.inbox.refs_calls = 0
    writes = (len(ports.tracker.updated_bodies), ports.tracker.comment_on_issue_calls)
    assert judge(ports) == [] and ports.inbox.refs_calls == 0
    assert (len(ports.tracker.updated_bodies), ports.tracker.comment_on_issue_calls) == writes
    assert ports.tracker.closed_issues == ["GH-5"]


def test_a_parent_of_three_independent_parts_all_merged_is_closed_by_the_sweep():
    """GH-837: with several sinks no part carries `Closes`; the sweep closes the parent."""
    independent = [{"title": t, "body": t, "depends_on": []} for t in "abc"]
    state = split_state(
        parts=independent,
        split_issues={"1": URL.format(8), "2": URL.format(9), "3": URL.format(10)},
    )
    ports = close_ports(state, parts=(COMPLETED, COMPLETED, COMPLETED))

    lines = judge(ports)

    assert lines[-1] == "agentic: split: GH-5: parent closed"
    assert "split_closed_at" in ports.documents.load("GH-5")
    assert ports.tracker.closed_issues == ["GH-5"]


def test_a_cut_after_the_record_keeps_the_parent_open_and_the_next_round_only_closes():
    ports = close_ports(split_state(), **{"7": "Blocked by: #5"})
    ports.tracker.close_issue_failures = [ValueError("gh issue close failed")]

    assert judge(ports, report_failures=True) == [
        "agentic: split: GH-5: 1 dependents re-pointed",
        "agentic: split: GH-5: close unfinished",
    ]
    assert ports.tracker.closed_issues == []
    first_record = ports.documents.load("GH-5")["split_closed_at"]

    assert judge(ports) == ["agentic: split: GH-5: parent closed"]
    assert ports.tracker.closed_issues == ["GH-5"]
    assert ports.documents.load("GH-5")["split_closed_at"] == first_record
    assert len(ports.tracker.updated_bodies) == 1


def test_a_record_that_cannot_be_written_means_no_close():
    ports = close_ports(split_state())

    def refuse(task_id, values):
        raise OSError("disk full")

    ports.documents.record_closure = refuse

    assert judge(ports, report_failures=True) == ["agentic: split: GH-5: close unfinished"]
    assert ports.tracker.closed_issues == []


def test_a_part_whose_verdict_is_unknown_leaves_the_parent_open_and_another_is_still_judged():
    first = split_state("GH-5", first=8)
    second = split_state("GH-6", first=20)
    ports = close_ports(first, second)
    ports.tracker.states.update({20: COMPLETED, 21: COMPLETED})

    judge(ports, verdict=lambda n: "unknown" if n == 9 else "resolved")

    assert ports.tracker.closed_issues == ["GH-6"]
    assert "split_closed_at" not in ports.documents.load("GH-5")


def test_part_verdict_reads_a_git_failure_as_unknown(tmp_path):
    ports = memory_ports()
    ports.tracker.states[8] = COMPLETED
    ports.documents.save({"id": "GH-8", "merge_commit": "abc"})

    def boom(*args, **kwargs):
        raise GitError("is_ancestor failed")

    ports.workspace.is_ancestor = boom
    cfg = Configuration(product_dir=tmp_path)

    assert poll._part_verdict(cfg, ports, ports.workspace.upstream, 8) == "unknown"


def test_a_part_still_in_the_queue_means_no_call_for_that_parent():
    ports = close_ports(split_state())
    ports.tracker._queue = [5, 9]
    ports.documents.save({"id": "GH-9", "title": "t", "description": "d"})

    assert judge(ports) == []
    assert ports.tracker.closed_issues == [] and ports.tracker.commented_issues == []


def abandoned_ports(parts=(COMPLETED, NOT_PLANNED), **bodies):
    return close_ports(split_state(), parts=parts, **bodies)


def test_a_not_planned_last_part_gets_one_comment_across_two_sweeps_and_the_parent_stays_open():
    ports = abandoned_ports()

    assert judge(ports) == ["agentic: split: GH-5: part 2 abandoned, escalated"]
    assert judge(ports) == []

    ((reference, text),) = ports.tracker.commented_issues
    assert reference == "5" and text.endswith("<!-- agentic-split-abandoned: GH-5 part 2 -->")
    assert "No open part of this split depended on it." in text
    assert "No other last part of this split is still open." in text
    assert ports.tracker.closed_issues == [] and ports.tracker.labels == []
    assert ports.documents.load("GH-5")["split_abandoned_at"]


def test_a_not_planned_middle_part_names_its_open_dependent_and_a_second_adds_nothing():
    ports = abandoned_ports(parts=(NOT_PLANNED, OPEN))

    assert judge(ports) == ["agentic: split: GH-5: part 1 abandoned, escalated"]
    ((_, text),) = ports.tracker.commented_issues
    assert "#9 depended on it and may launch without it" in text
    assert "still wait on #9 and on any open carve-out follow-up" in text

    ports.tracker.states[9] = NOT_PLANNED
    assert judge(ports) == [] and len(ports.tracker.commented_issues) == 1


def test_the_comment_through_the_sweep_reflects_the_states_read_with_no_extra_reads():
    ports = abandoned_ports(parts=(NOT_PLANNED, COMPLETED))
    ports.documents.save({**split_state(), "split_repointed_at": "2026-11-15T10:00:00+00:00"})
    reads: list[int] = []
    listings: list[str] = []
    tracker, inbox = ports.tracker, ports.inbox
    read_state, read_comments = tracker.issue_state, tracker.issue_comments
    tracker.issue_state = lambda number: reads.append(number) or read_state(number)
    tracker.issue_comments = lambda task_id: listings.append(task_id) or read_comments(task_id)

    assert judge(ports) == ["agentic: split: GH-5: part 1 abandoned, escalated"]

    ((_, text),) = tracker.commented_issues
    assert reads == [8, 9] and listings == ["GH-5"] and inbox.refs_calls == 0
    assert "already closed: #9" in text and "may launch" not in text
    assert "No other last part of this split is still open." in text


def test_a_marker_already_in_the_comments_posts_nothing_and_the_record_is_written():
    ports = abandoned_ports()
    ports.tracker.earlier = ["<!-- agentic-split-abandoned: GH-5 part 2 -->"]

    assert judge(ports) == ["agentic: split: GH-5: part 2 abandoned, escalated"]
    assert ports.tracker.commented_issues == []
    assert ports.documents.load("GH-5")["split_abandoned_at"]


def test_an_abandoned_part_that_is_reopened_and_merged_lets_the_parent_close():
    ports = abandoned_ports()
    judge(ports)
    ports.tracker.states[9] = COMPLETED

    assert judge(ports) == ["agentic: split: GH-5: parent closed"]
    assert ports.tracker.closed_issues == ["GH-5"]


NUMBERS = [11, 12, 13, 14, 15]


def escalation(depends, part, open_parts, repointed=True):
    parts = [{"title": "t", "body": "b", "depends_on": deps} for deps in depends]
    text = split_sweep._escalation_text(
        {"parts": parts}, NUMBERS, part, "<!-- m -->", frozenset(open_parts), repointed
    )
    assert "chain" not in text and "free" not in text
    assert text.endswith("<!-- m -->") and f"Part {part} (#{NUMBERS[part - 1]})" in text
    return text


def test_the_comment_names_each_open_direct_dependent_and_lists_the_closed_ones_apart():
    text = escalation([[], [1], [1], [], [1]], part=1, open_parts={2, 4, 5})

    assert "#12" in text and "#15" in text and "may launch without it" in text
    assert "#13" not in text.split("already closed")[0] and "already closed: #13" in text
    assert "#14" in text.split("As of this sweep:")[1]  # an open sink of the other branch


def test_a_part_nobody_depended_on_has_no_open_dependent_to_name():
    text = escalation([[], [], [1]], part=2, open_parts={1, 3})

    assert "No open part of this split depended on it." in text
    assert "may launch" not in text and "already closed" not in text


def test_a_part_whose_dependents_are_all_closed_says_none_is_open():
    text = escalation([[], [1]], part=1, open_parts=set())

    assert "No open part of this split depended on it." in text and "already closed: #12" in text


def test_the_sinks_are_named_only_when_the_repoint_is_recorded():
    recorded = escalation([[], [1], []], part=1, open_parts={2, 3}, repointed=True)
    pending = escalation([[], [1], []], part=1, open_parts={2, 3}, repointed=False)

    assert "still wait on #12, #13 and on any open carve-out follow-up" in recorded
    assert "#13" not in pending
    assert "waited on the original task still waits on this issue" in pending


def test_with_two_last_parts_the_abandoned_one_is_left_out_of_the_sinks():
    text = escalation([[], []], part=2, open_parts={1})

    assert "still wait on #11 and on any open carve-out" in text and "#12" in text
    assert "#12," not in text.split("still wait on")[1]


def test_with_two_last_parts_and_the_other_closed_no_sink_is_open():
    text = escalation([[], []], part=2, open_parts=set())

    assert "No other last part of this split is still open." in text
    assert "still wait on" not in text


def test_the_closing_note_says_no_pr_recorded_for_a_part_with_no_document():
    ports = close_ports(split_state())

    judge(ports)

    assert ports.tracker.close_comments["GH-5"].count("no PR recorded") == 2


def test_split_closed_at_and_split_abandoned_at_survive_a_real_document_round_trip(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save(split_state("GH-5"))
    documents.save(split_state("GH-6", first=20))
    ports = memory_ports(documents=documents)
    ports.tracker._queue = [5, 6]
    ports.tracker.states.update({8: COMPLETED, 9: COMPLETED, 20: COMPLETED, 21: NOT_PLANNED})

    split_sweep.sweep(ports, poll.queue_documents(ports), verdict=resolved)

    assert documents.load("GH-5")["split_closed_at"].endswith("+00:00")
    assert documents.load("GH-6")["split_abandoned_at"].endswith("+00:00")
    assert isinstance(poll.queue_documents(ports)[5]["split_closed_at"], str)


# -- carve-out follow-ups as re-point targets (GH-719) -----------------------------------------

LAST = 9  # the last part of `split_state()`
FOLLOW_UP = 20


def carved(**bodies):
    """The ports of a split parent GH-5 (parts #8, #9) and an open carve-out follow-up #20 whose
    marker names the last part."""
    follow_up = f"## Carved-out steps\n\nBlocked by: #{LAST}\n\n{carve_out.marker('GH-5', LAST)}"
    return {str(FOLLOW_UP): follow_up, **bodies}


def test_a_dependent_still_on_the_parent_is_re_pointed_to_the_last_part_and_the_follow_up():
    ports = sweep_ports(split_state(), **carved(**{"7": "Blocked by: #5\n\nbody"}))

    lines = split_sweep.sweep(ports, queued(ports))

    assert lines == ["agentic: split: GH-5: 1 dependents re-pointed"]
    assert ports.tracker.updated_bodies == [(7, "Blocked by: #9, #20\n\nbody")]
    assert ports.documents.load("GH-5")["split_repointed_at"]


def test_the_follow_up_is_never_edited_even_when_its_own_line_names_the_parent():
    follow_up = f"Blocked by: #5\n\n{carve_out.marker('GH-5', LAST)}"
    ports = sweep_ports(split_state(), **{str(FOLLOW_UP): follow_up, "7": "Blocked by: #5"})

    split_sweep.sweep(ports, queued(ports))

    assert [n for n, _ in ports.tracker.updated_bodies] == [7]


def test_a_marker_naming_another_issue_is_not_a_target():
    other = f"Blocked by: #77\n\n{carve_out.marker('GH-5', 77)}"
    ports = sweep_ports(split_state(), **{str(FOLLOW_UP): other, "7": "Blocked by: #5"})

    split_sweep.sweep(ports, queued(ports))

    assert ports.tracker.updated_bodies == [(7, "Blocked by: #9")]


def test_a_re_pointed_parent_whose_dependent_still_names_it_is_re_pointed_before_the_close():
    state = split_state(split_repointed_at="t")
    ports = close_ports(state, **carved(**{"7": "Blocked by: #5\n\nbody"}))

    lines = judge(ports)

    assert ports.tracker.updated_bodies == [(7, "Blocked by: #9, #20\n\nbody")]
    assert lines == ["agentic: split: GH-5: parent closed"]
    assert ports.tracker.closed_issues == ["GH-5"]


def test_without_a_follow_up_the_re_point_is_the_last_part_alone():
    ports = sweep_ports(split_state(), **{"7": "Blocked by: #5\n\nbody"})

    split_sweep.sweep(ports, queued(ports))

    assert ports.tracker.updated_bodies == [(7, "Blocked by: #9\n\nbody")]
    assert "#20" not in ports.tracker.commented_issues[0][1]


def test_a_dependent_already_on_the_last_part_is_left_alone_while_a_follow_up_is_open():
    state = split_state(split_repointed_at="t")
    ports = sweep_ports(state, **carved(**{"7": "Blocked by: #9"}))

    assert split_sweep.sweep(ports, queued(ports)) == []

    assert ports.tracker.updated_bodies == [] and ports.tracker.commented_issues == []


def test_append_blocker_through_the_real_re_point_adds_the_follow_up_once():
    ports = ports_with(**{"7": "Blocked by: #9\n\nx", "8": "Blocked by: #9, #11"})

    first = repoint_dependents(
        ports, LAST, [LAST, FOLLOW_UP], refs_of(ports), {LAST}, rewrite=carve_out.append_blocker
    )

    assert first == RepointResult(considered=2, changed=2, failed=0)
    assert sorted(ports.tracker.updated_bodies) == [
        (7, "Blocked by: #9, #20\n\nx"),
        (8, "Blocked by: #9, #20, #11"),
    ]

    writes = len(ports.tracker.updated_bodies)
    again = repoint_dependents(
        ports, LAST, [LAST, FOLLOW_UP], refs_of(ports), {LAST}, rewrite=carve_out.append_blocker
    )
    assert again.complete and len(ports.tracker.updated_bodies) == writes


def test_the_default_comment_is_todays_split_text_byte_for_byte():
    ports = ports_with(**{"7": "Blocked by: #5"})
    repoint_dependents(ports, 5, [8, 9], refs_of(ports), {5})

    assert ports.tracker.commented_issues == [
        (
            URL.format(7),
            "#5 was replaced by #8, #9 in this issue's blockers: #5 ended split into parts and "
            "is not closed by them, so this issue waits on the last part(s) instead.",
        )
    ]


def test_a_custom_comment_is_posted_with_the_parent_and_the_targets():
    ports = ports_with(**{"7": "Blocked by: #5"})
    seen = []

    def comment(parent, targets):
        seen.append((parent, list(targets)))
        return "custom text"

    repoint_dependents(
        ports, 5, [5, 9], refs_of(ports), {9}, rewrite=carve_out.append_blocker, comment=comment
    )

    assert seen == [(5, [5, 9])]
    assert ports.tracker.commented_issues == [(URL.format(7), "custom text")]


@pytest.mark.parametrize(
    "old",
    [
        "Blocked by: #5",
        "  Blocked by: #5  ",
        "Blocked by: #5, #6",
        "```\nBlocked by: #5\n```\nBlocked by: #5",
        "~~~\nBlocked by: #5\n~~~\nBlocked by: #5\n",
        "x\r\nBlocked by: #5\r\ny\r\n",
        "Blocked by: #5\n\nBlocked by: #5, #6",
        "Blocked by: #5\nBlocked by: #9",
    ],
)
def test_append_blocker_output_passes_both_readers_of_the_re_point(old):
    new = carve_out.append_blocker(old, 5, [5, 9])

    assert new is not None
    assert split_sweep._post_condition(old, new, 5, [5, 9])
    assert rules.repoint_confined(old, new, 5)
    assert carve_out.append_blocker(new, 5, [5, 9]) is None


def test_append_blocker_leaves_a_fenced_line_untouched():
    old = "```\nBlocked by: #5\n```\nBlocked by: #5"

    assert (
        carve_out.append_blocker(old, 5, [5, 9]) == "```\nBlocked by: #5\n```\nBlocked by: #5, #9"
    )


# --- the carrier gate (GH-1104) -------------------------------------------------------

MARKED = "Part of the narrowed work.\n\n<!-- agentic-closes: #5 -->\n"
HELD = "agentic: split: GH-5: close held by #20, #21"


def carrier_ports(*, recorded=False, **more):
    """GH-5 split into #8 and #9, both merged; #20 and #21 are open issues that were never
    recorded as parts and carry only the parent's marker; #7 still waits on the parent."""
    state = split_state(**more)
    if recorded:
        state["split_repointed_at"] = "2026-11-23T19:50:00+00:00"
        state["split_closed_at"] = "2026-11-23T19:59:00+00:00"
    return close_ports(
        state, **{"7": "Blocked by: #5\n\nbody", "20": MARKED, "21": MARKED + "more"}
    )


def test_open_carriers_hold_a_parent_whose_close_is_already_recorded():
    """The incident: every part merged, `split_closed_at` recorded, two issues carry the marker."""
    ports = carrier_ports(recorded=True)
    before = ports.documents.load("GH-5")

    assert judge(ports, report_failures=True) == [HELD]
    assert ports.tracker.closed_issues == [] and ports.tracker.updated_bodies == []
    assert ports.documents.load("GH-5") == before


def test_open_carriers_hold_the_re_point_and_its_record():
    ports = carrier_ports()

    assert judge(ports, report_failures=True) == [HELD]
    assert ports.tracker.updated_bodies == [] and ports.tracker.commented_issues == []
    assert ports.tracker.closed_issues == []
    document = ports.documents.load("GH-5")
    assert "split_repointed_at" not in document and "split_closed_at" not in document


def test_a_held_parent_is_silent_without_report_failures():
    ports = carrier_ports()

    assert judge(ports) == [] and ports.tracker.closed_issues == []


def test_a_carrier_that_is_closed_lets_the_parent_be_re_pointed_recorded_and_closed():
    """Also the carrier closed as not planned: it is no longer in the open list."""
    ports = carrier_ports()
    assert judge(ports) == []

    ports.inbox.refs = [ref for ref in ports.inbox.refs if not ref.url.endswith(("/20", "/21"))]

    assert judge(ports) == [
        "agentic: split: GH-5: 1 dependents re-pointed",
        "agentic: split: GH-5: parent closed",
    ]
    assert ports.tracker.updated_bodies == [(7, "Blocked by: #9\n\nbody")]
    assert ports.tracker.closed_issues == ["GH-5"]
    assert {"split_repointed_at", "split_closed_at"} <= set(ports.documents.load("GH-5"))


def test_a_recorded_part_carrying_the_marker_is_not_a_carrier():
    """GH-592: the terminal child of a split-again part carries the marker and is a part."""
    ports = close_ports(split_state(), **{"7": "Blocked by: #5", "9": MARKED})
    ports.documents.save({"id": "GH-9", "status": "split", "title": "t", "description": "d"})

    assert judge(ports) == [
        "agentic: split: GH-5: 1 dependents re-pointed",
        "agentic: split: GH-5: parent closed",
    ]
    assert ports.tracker.closed_issues == ["GH-5"]


def test_a_marker_quoted_in_backticks_or_a_fence_is_not_a_carrier():
    quoted = (
        "Narrowed: the line `<!-- agentic-closes: #5 -->` moved.\n\n"
        "```\n<!-- agentic-closes: #5 -->\n```"
    )
    ports = close_ports(split_state(), **{"20": quoted})

    assert judge(ports) == ["agentic: split: GH-5: parent closed"]
    assert ports.tracker.closed_issues == ["GH-5"]


def test_a_failed_read_of_the_open_issues_closes_and_re_points_nothing():
    pending = carrier_ports()
    pending.inbox.refs_error = ValueError("gh issue list failed")
    assert judge(pending) == []
    assert pending.tracker.closed_issues == [] and pending.tracker.updated_bodies == []
    assert "split_repointed_at" not in pending.documents.load("GH-5")

    recorded = carrier_ports(recorded=True)
    recorded.inbox.refs_error = OSError("gh unreachable")
    assert judge(recorded) == []
    assert recorded.tracker.closed_issues == [] and recorded.tracker.updated_bodies == []


# -- replaced parts: a successor stands in its replaced part's place ---------------------------

SUCCESSOR = 30
REPLACED = [{"part": 2, "issue": LAST, "by": SUCCESSOR}]


def replaced_ports(successor, *, old=COMPLETED, **bodies):
    """The parent of `split_state()` whose last part was replaced by `SUCCESSOR`."""
    ports = close_ports(split_state(replaced_parts=REPLACED), parts=(COMPLETED, old), **bodies)
    ports.tracker.states[SUCCESSOR] = successor
    return ports


def test_part_numbers_without_a_record_are_the_split_issues_in_order():
    assert split_sweep.part_numbers(split_state()) == [8, LAST]
    assert split_sweep.part_numbers(split_state(replaced_parts=REPLACED)) == [8, SUCCESSOR]


def test_an_incomplete_split_has_no_part_numbers_even_with_a_record():
    cut = split_state(split_issues={"1": URL.format(8)}, replaced_parts=REPLACED)
    assert split_sweep.part_numbers(cut) is None


def test_a_parent_waits_while_the_successor_is_open():
    ports = replaced_ports(OPEN)

    assert judge(ports) == []
    assert ports.tracker.close_comments == {}
    assert "split_closed_at" not in ports.documents.load("GH-5")


def test_a_parent_is_done_when_the_successor_is_completed_and_resolved():
    # The old leaf is not read: even abandoned, it no longer counts.
    ports = replaced_ports(COMPLETED, old=NOT_PLANNED)

    assert judge(ports) == ["agentic: split: GH-5: parent closed"]
    assert f"- #{SUCCESSOR}: " in ports.tracker.close_comments["GH-5"]
    assert f"- #{LAST}: " not in ports.tracker.close_comments["GH-5"]


def test_a_completed_old_leaf_never_makes_the_parent_abandoned():
    ports = replaced_ports(OPEN, old=COMPLETED)

    judge(ports)

    assert "split_abandoned_at" not in ports.documents.load("GH-5")
    assert ports.tracker.comment_on_issue_calls == 0


def test_an_abandoned_successor_is_escalated_under_its_own_number():
    # The old leaf completed: only the successor's verdict counts.
    ports = replaced_ports(NOT_PLANNED, old=COMPLETED)

    assert judge(ports) == ["agentic: split: GH-5: part 2 abandoned, escalated"]

    ((_, text),) = ports.tracker.commented_issues
    assert f"Part 2 (#{SUCCESSOR}) of this split was abandoned" in text


def test_dependents_are_re_pointed_to_the_successor_of_the_last_part():
    ports = replaced_ports(OPEN, **{"7": "Blocked by: #5\n\nbody"})

    judge(ports)

    assert ports.tracker.updated_bodies == [(7, f"Blocked by: #{SUCCESSOR}\n\nbody")]


def test_a_malformed_entry_neither_raises_nor_stops_the_other_parents(tmp_path):
    documents = FilesystemTaskDocuments(tmp_path)
    documents.save(split_state("GH-5", replaced_parts=[{"part": 2, "issue": LAST}, "x"]))
    documents.save(split_state("GH-6", first=20))
    ports = memory_ports(documents=documents)
    ports.tracker._queue = [5, 6]
    ports.tracker.states.update({n: COMPLETED for n in (8, 9, 20, 21)})

    lines = split_sweep.sweep(ports, poll.queue_documents(ports), verdict=resolved)

    assert lines == ["agentic: split: GH-5: parent closed", "agentic: split: GH-6: parent closed"]


@pytest.mark.parametrize("stored", [None, 7, "9 by 30", ["x"], [None, {"issue": [9], "by": 30}]])
def test_part_numbers_never_raises_on_what_replaced_parts_holds(stored):
    assert split_sweep.part_numbers(split_state(replaced_parts=stored)) == [8, LAST]
