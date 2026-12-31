"""The `split` node (ADR-0054) with a fake tracker and a fake inbox: a plan that does not
fit becomes labelled issues, one per part, and the task ends `split`; a cut `gh` resumes without
duplicating; a part splits again up to depth 2 and no further."""

from datetime import datetime

import pytest

from agentic.core.process.application.ports import TrackerRateLimited
from agentic.core.process.application.split import SPLIT, split
from agentic.core.process.application.tracker_only import TRACKER_WORK
from agentic.core.process.domain import pull_request, rules
from agentic.core.process.domain.task import apply
from agentic.shared.configuration import Configuration
from tests.fakes import memory_ports

pytestmark = pytest.mark.anyio

PARTS = [
    {"title": "Catalogue", "body": "Extract the strings.", "depends_on": []},
    {"title": "Screens", "body": "Translate the screens.", "depends_on": [1]},
    {"title": "Emails", "body": "Translate the emails.", "depends_on": [1]},
    {"title": "Cleanup", "body": "Drop the old strings.", "depends_on": [2, 3]},
]
STATE = {
    "id": "GH-53",
    "title": "The whole app in English",
    "description": "Make the app English.",
    "status": "planned",
    "parts": PARTS,
    "invariants": ["No string is hard coded.", "Every part ships alone."],
}


def ports_with_numbered_issues():
    ports = memory_ports()
    ports.tracker.issue_numbers_from = 101
    return ports


async def test_a_plan_that_does_not_fit_opens_labelled_issues_and_ends_split(tmp_path):
    ports = ports_with_numbered_issues()
    patch = await split(STATE, Configuration(product_dir=tmp_path), ports)

    assert patch["status"] == "split"
    assert ports.tracker.opened_labels == ["agentic"] * 4
    assert [title for title, _ in ports.tracker.opened_issues] == [p["title"] for p in PARTS]
    bodies = [body for _, body in ports.tracker.opened_issues]
    # The syntax the poller already reads, on the first line, one line naming every blocker.
    assert [rules.blockers_from_body(b) for b in bodies] == [(), (101,), (101,), (102, 103)]
    for number, body in enumerate(bodies, 1):
        assert rules.split_part_of(body) == ("GH-53", number, 1)
        assert "1. No string is hard coded.\n2. Every part ships alone." in body
        assert ".agentic/tasks/GH-53.md" in body and "agentic/GH-53" in body
    assert patch["current_role"] == "PjM"
    assert datetime.fromisoformat(patch["finished_at"]).tzinfo is not None
    saved = ports.documents.saved[-1]
    assert saved["status"] == "split" and sorted(saved["split_issues"]) == ["1", "2", "3", "4"]
    ((task_id, text),) = ports.tracker.comments
    assert task_id == "GH-53" and "NOT relaunched" in text
    assert "split into 4 issues, each with its own pull request:" in text
    assert "chained" not in text
    # No part of this record has reasons: each edge is listed without one.
    assert "Dependencies:\n- part 2 needs part 1\n- part 3 needs part 1\n" in text
    assert all(f"/issues/{n}" in text for n in (101, 102, 103, 104))


async def test_a_split_without_build_spending_says_the_build_is_in_the_parts(tmp_path):
    state = {
        **STATE,
        "cost_usd": 1.5,
        "runs": [{"role": "Tech Lead", "section": "Tech Lead", "cost_usd": 1.5}],
    }
    ports = ports_with_numbered_issues()
    await split(state, Configuration(product_dir=tmp_path), ports)
    ((_, text),) = ports.tracker.comments
    expected = "definition >= 1.50 USD · build: in the parts · unattributed 0.00 USD"
    assert f"\n\n{expected}\n\nThis task is NOT relaunched" in text
    assert "build >=" not in text


async def test_a_split_with_a_costed_development_run_shows_the_build_figure(tmp_path):
    state = {
        **STATE,
        "cost_usd": 4.5,
        "runs": [
            {"role": "Tech Lead", "section": "Tech Lead", "cost_usd": 1.5},
            {"role": "Developer", "section": "Developer: api", "cost_usd": 3.0},
        ],
    }
    ports = ports_with_numbered_issues()
    await split(state, Configuration(product_dir=tmp_path), ports)
    ((_, text),) = ports.tracker.comments
    expected = "definition >= 1.50 USD · build >= 3.00 USD · unattributed 0.00 USD"
    assert f"\n\n{expected}\n\nThis task is NOT relaunched" in text
    assert "in the parts" not in text


async def test_a_retry_after_a_cut_at_part_two_opens_only_what_is_missing(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    first = ports_with_numbered_issues()
    first.tracker.open_issue_fails_on = {1}
    cut = await split(STATE, cfg, first)

    assert cut["escalation_class"] == "failure" and cut["status"] == "waiting_on_human"
    assert "part 2" in cut["escalated"] and "1 of 4" in cut["escalated"]
    assert len(first.tracker.opened_issues) == 1 and first.tracker.comments == []
    paused = apply(first.documents.saved[-1], cut)
    assert paused["split_issues"] == {"1": "https://github.com/o/r/issues/101"}

    # The resumption: the state keeps part 1, and the inbox also shows part 2, which `gh`
    # created but the document never recorded.
    second = memory_ports()
    second.tracker.issue_numbers_from = 103
    part_two = (
        "https://github.com/o/r/issues/102",
        f"Blocked by: #101\n\nbody\n\n{rules.split_marker('GH-53', 2, 1)}",
    )
    second.inbox._open_issues = [part_two]
    resumed = apply(paused, rules.resumed(paused, None, at="2026-11-06T12:00:00+00:00"))
    assert rules.resume_target(resumed) == "split"
    done = await split(resumed, cfg, second)

    assert done["status"] == "split"
    assert [title for title, _ in second.tracker.opened_issues] == ["Emails", "Cleanup"]
    final = second.documents.saved[-1]
    assert final["split_issues"]["2"] == "https://github.com/o/r/issues/102"
    # Cleanup is blocked by the screens issue found in the inbox and by the new emails one.
    assert rules.blockers_from_body(second.tracker.opened_issues[1][1]) == (102, 103)


async def test_a_part_at_the_depth_cap_does_not_split_and_escalates_estimate(tmp_path):
    ports = ports_with_numbered_issues()
    part = {
        **STATE,
        "type": "platform_enhancement",
        "description": f"Blocked by: #5\n\nBuild it.\n\n{rules.split_marker('GH-9', 2, 2)}",
    }
    patch = await split(part, Configuration(product_dir=tmp_path), ports)

    assert ports.tracker.opened_issues == [] and ports.tracker.comments == []
    assert patch["escalation_class"] == "estimate" and patch["status"] == "waiting_on_human"
    assert "cannot split again" in patch["escalated"]
    # The same pause the plan stage raises (`rules.part_over_line`), figures unknown.
    assert patch["fit_question"] is True and "not known" in patch["escalated"]
    assert "proposed_estimate" not in patch
    assert "Build it whole" not in patch["escalated"]
    # A resume waives nothing: the plan is made again.
    paused = apply(part, patch)
    resumption = rules.resumed(paused, "Cut the emails.", at="2026-11-06T12:00:00+00:00")
    assert "fit_waived" not in resumption and resumption["parts"] == []
    assert rules.resume_target(apply(paused, resumption)) == "plan"


async def test_a_part_at_depth_one_splits_into_parts_at_depth_two_naming_itself(tmp_path):
    ports = ports_with_numbered_issues()
    part = {
        **STATE,
        "id": "GH-60",
        "description": f"Build it.\n\n{rules.split_marker('GH-53', 3, 1)}",
    }
    patch = await split(part, Configuration(product_dir=tmp_path), ports)

    assert patch["status"] == "split"
    bodies = [body for _, body in ports.tracker.opened_issues]
    assert len(bodies) == 4
    for number, body in enumerate(bodies, 1):
        assert rules.split_part_of(body) == ("GH-60", number, 2)


async def test_a_retry_finds_the_part_opened_with_a_marker_that_has_no_depth(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    ports = ports_with_numbered_issues()
    ports.inbox._open_issues = [
        ("https://github.com/o/r/issues/101", "Old\n\n<!-- agentic-split: GH-53 part 1 -->")
    ]
    await split(STATE, cfg, ports)

    assert len(ports.tracker.opened_issues) == 3
    assert ports.documents.saved[-1]["split_issues"]["1"] == "https://github.com/o/r/issues/101"


@pytest.mark.parametrize("failing", ["open_issues", "comment"])
async def test_a_gh_failure_outside_the_creation_escalates_failure_and_resumes_complete(
    failing, tmp_path
):
    cfg = Configuration(product_dir=tmp_path)
    ports = ports_with_numbered_issues()

    def broken(*_args):
        raise ValueError("gh: boom")

    target = ports.inbox if failing == "open_issues" else ports.tracker
    setattr(target, failing, broken)
    cut = await split(STATE, cfg, ports)

    assert cut["escalation_class"] == "failure" and "boom" in cut["escalated"]
    assert (failing == "comment") == (len(ports.tracker.opened_issues) == 4)
    paused = apply(ports.documents.saved[-1], cut)
    assert paused.get("status") != "split"

    again = ports_with_numbered_issues()
    done = await split(
        apply(paused, rules.resumed(paused, None, at="2026-11-06T12:00:00+00:00")), cfg, again
    )
    assert done["status"] == "split"
    assert len(again.tracker.comments) == 1
    created = len(ports.tracker.opened_issues) + len(again.tracker.opened_issues)
    assert created == 4


def test_the_reader_of_blockers_unites_every_blocked_by_line():
    # A part still lists all its blockers on one line; the reader no longer needs it to.
    assert rules.blockers_from_body("Blocked by: #1\nBlocked by: #2, #1\n\nbody") == (1, 2)
    assert rules.blockers_from_body("Blocked by: #1, #2\n\nbody") == (1, 2)


# The split posts the plan's own tracker checklist (GH-350, ADR-0062) and re-points the
# dependents itself (GH-619): no item is derived or asks the human to close or re-point.
BLOCKED = ("https://github.com/o/r/issues/77", "Blocked by: #53\n\nWaits for the whole task.")
WITH_CHECKLIST = {**STATE, "tracker_checklist": ["Close #12 as superseded"]}


def checklist_comments(ports):
    return [text for _, text in ports.tracker.comments if text.startswith(TRACKER_WORK)]


def split_comments(ports):
    return [text for _, text in ports.tracker.comments if text.startswith(SPLIT)]


def ports_with_a_blocked_issue(body=BLOCKED[1]):
    """Ports whose inbox lists issue #77 waiting on `GH-53`, wired to the tracker's writes."""
    ports = ports_with_numbered_issues()
    ports.inbox._open_issues = [(BLOCKED[0], body)]
    ports.inbox.issues["77"] = {"id": "GH-77", "title": "Next", "description": body}
    ports.tracker.inbox = ports.inbox
    return ports


async def test_a_split_posts_the_plans_own_checklist_unchanged_before_the_split_comment(tmp_path):
    ports = ports_with_a_blocked_issue()
    patch = await split(WITH_CHECKLIST, Configuration(product_dir=tmp_path), ports)

    assert patch["status"] == "split"
    (posted,) = checklist_comments(ports)
    assert posted.count("- [ ]") == 1 and "- [ ] Close #12 as superseded" in posted
    assert "re-point" not in posted and "close #53" not in posted
    assert [text.split(":")[0] for _, text in ports.tracker.comments] == [
        TRACKER_WORK.split(":")[0],
        SPLIT.split(":")[0],
    ]
    saved = ports.documents.saved[-1]
    assert saved["tracker_checklist"] == ["Close #12 as superseded"]
    assert saved["tracker_checklist_posted"]["hash"] == rules.tracker_hash(
        saved["tracker_checklist"]
    )
    assert rules.tracker_marker("GH-53", saved["tracker_checklist"]) in posted


async def test_a_split_without_a_checklist_posts_only_the_split_comment(tmp_path):
    ports = ports_with_a_blocked_issue()
    patch = await split(STATE, Configuration(product_dir=tmp_path), ports)

    assert patch["status"] == "split"
    assert checklist_comments(ports) == [] and len(split_comments(ports)) == 1
    assert "tracker_checklist" not in patch and "tracker_checklist_posted" not in patch


def edits(ports):
    return [entry for entry in ports.tracker.events if entry == "update_issue_body"]


def dependent_comments(ports):
    return [(ref, text) for ref, text in ports.tracker.commented_issues if ref == BLOCKED[0]]


async def test_a_cut_split_comment_and_its_resume_edit_and_comment_on_the_dependent_once(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    first = ports_with_a_blocked_issue()
    real = first.tracker.comment

    def comment(task_id, text):
        if text.startswith(SPLIT):
            raise ValueError("gh: boom")
        real(task_id, text)

    first.tracker.comment = comment
    cut = await split(STATE, cfg, first)

    assert cut["escalation_class"] == "failure" and "split comment" in cut["escalated"]
    # The sweep ran after the parts were open; the last part is the fourth, issue #104.
    assert first.tracker.updated_bodies == [(77, "Blocked by: #104\n\nWaits for the whole task.")]
    paused = apply(first.documents.saved[-1], cut)

    again = ports_with_a_blocked_issue()
    again.inbox._open_issues = [(BLOCKED[0], first.tracker.updated_bodies[0][1])]
    again.inbox.issues["77"]["description"] = first.tracker.updated_bodies[0][1]
    done = await split(
        apply(paused, rules.resumed(paused, None, at="2026-11-06T12:00:00+00:00")), cfg, again
    )

    assert done["status"] == "split"
    assert edits(again) == [] and dependent_comments(again) == []
    assert len(edits(first)) == 1 and len(dependent_comments(first)) == 1
    assert "#53" in dependent_comments(first)[0][1] and "#104" in dependent_comments(first)[0][1]
    assert "did not finish" not in split_comments(again)[0]


async def test_a_dependent_edited_only_on_its_blocked_by_line(tmp_path):
    body = "Intro\r\nBlocked by: #53, #9\r\n```\nBlocked by: #53\n```\n<!-- marker -->"
    ports = ports_with_a_blocked_issue(body)
    await split(STATE, Configuration(product_dir=tmp_path), ports)

    ((number, written),) = ports.tracker.updated_bodies
    assert number == 77
    assert written == body.replace("Blocked by: #53, #9", "Blocked by: #104, #9", 1)


async def test_an_unreadable_open_issue_list_ends_split_with_the_read_failure_line(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    first = ports_with_a_blocked_issue()
    first.inbox.refs_error = ValueError("gh: boom secret")
    patch = await split(STATE, cfg, first)

    assert patch["status"] == "split" and edits(first) == []
    (text,) = split_comments(first)
    assert "the open issues could not be read; the sweep of part 2 finishes it." in text
    assert "secret" not in text

    again = ports_with_a_blocked_issue()
    again.tracker.issue_numbers_from = 101
    paused = {**STATE, "split_issues": dict(first.documents.saved[-1]["split_issues"])}
    await split(paused, cfg, again)
    assert len(edits(again)) == 1 and len(dependent_comments(again)) == 1


async def test_a_rate_limit_on_the_list_or_a_dependent_ends_split_with_the_stopped_line(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    on_list = ports_with_a_blocked_issue()
    on_list.inbox.refs_error = TrackerRateLimited("gh: slow down")
    on_dependent = ports_with_a_blocked_issue()
    on_dependent.inbox.task_errors = set()
    read = on_dependent.inbox.task

    def limited(number):
        if number == 77:
            raise TrackerRateLimited("gh: slow down")
        return read(number)

    on_dependent.inbox.task = limited

    for ports in (on_list, on_dependent):
        patch = await split(STATE, cfg, ports)
        assert patch["status"] == "split" and edits(ports) == []
        assert (
            "the tracker stopped answering; the sweep of part 2 finishes it."
            in (split_comments(ports)[0])
        )


async def test_a_failed_edit_of_a_dependent_is_counted_in_the_split_comment(tmp_path):
    ports = ports_with_a_blocked_issue()
    ports.tracker.body_errors = {77}
    patch = await split(STATE, Configuration(product_dir=tmp_path), ports)

    assert patch["status"] == "split"
    assert "1 of 1 failed; the sweep of part 2 finishes it." in split_comments(ports)[0]
    assert dependent_comments(ports) == []


async def test_a_task_without_an_issue_number_re_points_nothing(tmp_path):
    ports = ports_with_a_blocked_issue()
    state = {**STATE, "id": "local-1", "tracker_checklist": ["Close #12"]}
    await split(state, Configuration(product_dir=tmp_path), ports)

    assert edits(ports) == [] and ports.inbox.refs_calls == 0
    (posted,) = checklist_comments(ports)
    assert posted.count("- [ ]") == 1


async def test_a_failed_checklist_post_resumes_with_one_checklist_and_one_split_comment(tmp_path):
    cfg = Configuration(product_dir=tmp_path)
    first = ports_with_a_blocked_issue()
    first.tracker.comment_failures = 1  # the checklist is the first comment
    cut = await split(WITH_CHECKLIST, cfg, first)

    assert cut["escalation_class"] == "failure" and "tracker checklist" in cut["escalated"]
    assert len(first.tracker.opened_issues) == 4 and first.tracker.comments == []
    paused = apply(first.documents.saved[-1], cut)
    assert paused["tracker_checklist"] == ["Close #12 as superseded"]
    assert "tracker_checklist_posted" not in paused

    again = ports_with_a_blocked_issue()
    again.tracker.issue_numbers_from = 201
    done = await split(
        apply(paused, rules.resumed(paused, None, at="2026-11-06T12:00:00+00:00")), cfg, again
    )

    assert done["status"] == "split" and again.tracker.opened_issues == []
    assert len(checklist_comments(again)) == 1 and len(split_comments(again)) == 1


async def test_a_failed_split_comment_after_the_checklist_resumes_without_posting_it_again(
    tmp_path,
):
    cfg = Configuration(product_dir=tmp_path)
    first = ports_with_a_blocked_issue()
    real = first.tracker.comment

    def comment(task_id, text):
        if text.startswith(SPLIT):
            raise ValueError("gh: boom")
        real(task_id, text)

    first.tracker.comment = comment
    cut = await split(WITH_CHECKLIST, cfg, first)

    assert cut["escalation_class"] == "failure" and "split comment" in cut["escalated"]
    assert len(checklist_comments(first)) == 1
    paused = apply(first.documents.saved[-1], cut)
    assert paused["tracker_checklist_posted"]["hash"] == rules.tracker_hash(
        paused["tracker_checklist"]
    )

    again = ports_with_a_blocked_issue()
    again.tracker.earlier = [checklist_comments(first)[0]]  # what the issue already holds
    done = await split(
        apply(paused, rules.resumed(paused, None, at="2026-11-06T12:00:00+00:00")), cfg, again
    )

    assert done["status"] == "split"
    assert checklist_comments(again) == [] and len(split_comments(again)) == 1


async def test_a_resume_that_lost_the_posted_record_finds_the_marker_and_posts_nothing_again(
    tmp_path,
):
    cfg = Configuration(product_dir=tmp_path)
    first = ports_with_a_blocked_issue()
    real = first.tracker.comment

    def comment(task_id, text):
        if text.startswith(SPLIT):
            raise ValueError("gh: boom")
        real(task_id, text)

    first.tracker.comment = comment
    cut = await split(WITH_CHECKLIST, cfg, first)
    paused = apply(first.documents.saved[-1], cut)
    lost = {k: v for k, v in paused.items() if k != "tracker_checklist_posted"}

    again = ports_with_a_blocked_issue()
    again.tracker.earlier = [checklist_comments(first)[0]]
    done = await split(
        apply(lost, rules.resumed(lost, None, at="2026-11-06T12:00:00+00:00")), cfg, again
    )

    assert done["status"] == "split"
    assert checklist_comments(again) == [] and len(split_comments(again)) == 1
    assert again.documents.saved[-1]["tracker_checklist_posted"]["hash"] == rules.tracker_hash(
        paused["tracker_checklist"]
    )


# GH-592: the body says the kind and the guard of its part, and the one terminal child of a
# part that split also closes the part's issue.

GUARDED = [
    {**PARTS[0], "kind": "change", "guard": "Behind the `payment_methods` flag."},
    {**PARTS[1], "kind": "migration", "guard": "", "depends_on": [1]},
    {**PARTS[3], "kind": "change", "guard": "", "depends_on": [1, 2]},
]


async def test_each_body_names_its_kind_and_its_guard(tmp_path):
    ports = ports_with_numbered_issues()
    await split({**STATE, "parts": GUARDED}, Configuration(product_dir=tmp_path), ports)

    bodies = [body for _, body in ports.tracker.opened_issues]
    assert "Kind: change" in bodies[0] and "Guard: Behind the `payment_methods` flag." in bodies[0]
    assert "Kind: migration" in bodies[1] and "Guard:" not in bodies[1]
    assert all(rules.split_part_of(body) is not None for body in bodies)


async def test_only_the_terminal_child_of_a_part_closes_the_parts_issue(tmp_path):
    ports = ports_with_numbered_issues()
    part = {
        **STATE,
        "id": "GH-60",
        "parts": GUARDED,
        "description": f"Build it.\n\n{rules.split_marker('GH-53', 3, 1)}",
    }
    await split(part, Configuration(product_dir=tmp_path), ports)

    bodies = [body for _, body in ports.tracker.opened_issues]
    assert [
        pull_request.closes_lines(pull_request.closing_numbers(body, None)) for body in bodies
    ] == [
        "",
        "",
        "Closes #60",
    ]


async def test_a_part_body_with_no_lineage_is_the_body_as_it_was(tmp_path):
    ports = ports_with_numbered_issues()
    part = {
        **STATE,
        "id": "GH-60",
        "parts": GUARDED,
        "description": f"Build it.\n\n{rules.split_marker('GH-53', 3, 1)}",
    }
    await split(part, Configuration(product_dir=tmp_path), ports)

    assert ports.tracker.opened_issues[2][1] == (
        "Blocked by: #101, #102\n\nDrop the old strings.\n\nKind: change\n\n## Invariants\n\n"
        "1. No string is hard coded.\n2. Every part ships alone.\n\n"
        "Part 3 of 3 of GH-60. The plan and its interview are in `.agentic/tasks/GH-60.md`; "
        "the original task branch `agentic/GH-60` is context for reading, nothing to bring in."
        "\n\n<!-- agentic-split: GH-60 part 3 depth 2 -->\n\n<!-- agentic-closes: #60 -->"
    )


async def test_a_part_carries_the_sources_lineage_once_after_its_split_marker(tmp_path):
    lineage = "<!-- agentic-reroot: #40 count 1 -->"
    ports = ports_with_numbered_issues()
    part = {
        **STATE,
        "id": "GH-60",
        "parts": GUARDED,
        "description": f"Build it.\n\n{rules.split_marker('GH-53', 3, 1)}\n\n{lineage}",
    }
    await split(part, Configuration(product_dir=tmp_path), ports)

    bodies = [body for _, body in ports.tracker.opened_issues]
    for number, body in enumerate(bodies, 1):
        assert body.count("<!-- agentic-reroot") == 1
        assert f"{rules.split_marker('GH-60', number, 2)}\n\n{lineage}" in body


async def test_a_task_that_is_not_a_part_writes_no_closes_marker(tmp_path):
    ports = ports_with_numbered_issues()
    await split({**STATE, "parts": GUARDED}, Configuration(product_dir=tmp_path), ports)
    assert all("agentic-closes" not in body for _, body in ports.tracker.opened_issues)


def independent(n=3, **over):
    return [
        {
            "title": f"Part {i}",
            "body": f"Do {i}.",
            "depends_on": [],
            "depends_on_reasons": [],
            **over,
        }
        for i in range(1, n + 1)
    ]


def comment_of(ports):
    ((_, text),) = ports.tracker.comments
    return text


async def test_three_independent_parts_open_with_no_blocked_by_and_say_they_start_at_once(tmp_path):
    ports = ports_with_numbered_issues()
    await split({**STATE, "parts": independent()}, Configuration(product_dir=tmp_path), ports)

    bodies = [body for _, body in ports.tracker.opened_issues]
    assert all("Blocked by:" not in body for body in bodies)
    assert [rules.blockers_from_body(b) for b in bodies] == [(), (), ()]
    text = comment_of(ports)
    assert "The parts are independent: all start at once." in text
    assert "Dependencies:" not in text and "needs part" not in text


async def test_independent_parts_of_a_part_carry_no_closes_marker(tmp_path):
    ports = ports_with_numbered_issues()
    state = {
        **STATE,
        "id": "GH-60",
        "parts": independent(),
        "description": f"Build it.\n\n{rules.split_marker('GH-53', 3, 1)}",
    }
    await split(state, Configuration(product_dir=tmp_path), ports)

    assert rules.last_part_numbers(state["parts"]) == [1, 2, 3]
    bodies = [body for _, body in ports.tracker.opened_issues]
    assert all("agentic-closes" not in body for body in bodies)


async def test_one_real_edge_writes_one_blocked_by_line_and_a_dependencies_line(tmp_path):
    parts = independent()
    parts[1] = {**parts[1], "depends_on": [1], "depends_on_reasons": ["it imports the catalogue"]}
    ports = ports_with_numbered_issues()
    await split({**STATE, "parts": parts}, Configuration(product_dir=tmp_path), ports)

    bodies = [body for _, body in ports.tracker.opened_issues]
    assert [b.count("Blocked by:") for b in bodies] == [0, 1, 0]
    assert rules.blockers_from_body(bodies[1]) == (101,)
    text = comment_of(ports)
    assert "Dependencies:\n- part 2 needs part 1: it imports the catalogue\n" in text
    assert "The parts are independent" not in text
    # The reason is for the comment only, never for an issue body.
    assert all("it imports the catalogue" not in body for body in bodies)


async def test_a_reason_that_looks_like_a_blocked_by_line_never_reaches_a_body(tmp_path):
    parts = independent()
    parts[1] = {
        **parts[1],
        "depends_on": [1],
        "depends_on_reasons": ["needs the catalogue, Blocked by: #9 mid-text"],
    }
    plain = {**parts[1], "depends_on_reasons": ["needs the catalogue"]}
    cfg = Configuration(product_dir=tmp_path)
    with_text, without = ports_with_numbered_issues(), ports_with_numbered_issues()
    await split({**STATE, "parts": parts}, cfg, with_text)
    await split({**STATE, "parts": [parts[0], plain, parts[2]]}, cfg, without)

    assert with_text.tracker.opened_issues == without.tracker.opened_issues
    for _, body in with_text.tracker.opened_issues:
        assert 9 not in rules.blockers_from_body(body)
        assert rules.split_part_of(body) is not None
    assert "needs part 1: needs the catalogue, Blocked by: #9 mid-text" in comment_of(with_text)


async def test_a_reason_that_is_a_whole_blocked_by_line_is_not_shown_anywhere(tmp_path):
    parts = independent()
    parts[1] = {**parts[1], "depends_on": [1], "depends_on_reasons": ["Blocked by: #9"]}
    parts[2] = {**parts[2], "overlap_risk": "blocked by: #9"}
    ports = ports_with_numbered_issues()
    await split({**STATE, "parts": parts}, Configuration(product_dir=tmp_path), ports)

    assert "- part 2 needs part 1\n" in comment_of(ports)
    assert "#9" not in comment_of(ports)
    assert all("#9" not in body for _, body in ports.tracker.opened_issues)


async def test_an_overlap_risk_shows_in_the_comment_and_not_in_a_body(tmp_path):
    parts = independent()
    parts[1] = {**parts[1], "overlap_risk": "also edits cli.py"}
    ports = ports_with_numbered_issues()
    await split({**STATE, "parts": parts}, Configuration(product_dir=tmp_path), ports)

    assert "- part 2 may overlap: also edits cli.py" in comment_of(ports)
    assert all("also edits cli.py" not in body for _, body in ports.tracker.opened_issues)


async def test_a_retry_lists_the_same_edges_the_opened_bodies_carry(tmp_path):
    parts = independent()
    parts[2] = {**parts[2], "depends_on": [1], "depends_on_reasons": ["it needs part 1's module"]}
    state = {
        **STATE,
        "parts": parts,
        "split_issues": {
            "1": "https://github.com/o/r/issues/101",
            "2": "https://github.com/o/r/issues/102",
        },
    }
    ports = memory_ports()
    ports.tracker.issue_numbers_from = 103
    await split(state, Configuration(product_dir=tmp_path), ports)

    ((_, body),) = ports.tracker.opened_issues
    assert rules.blockers_from_body(body) == (101,)
    assert "- part 3 needs part 1: it needs part 1's module" in comment_of(ports)
