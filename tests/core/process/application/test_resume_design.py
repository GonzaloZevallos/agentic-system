"""`agentic resume` over a pause on a design question (GH-1357 part 4): the owner's `Design <n>:
<letter>` or rule closes it, with the real `resume.prepare` and the resume fake ports. Nothing is
recorded when a resume is refused."""

from typing import Any, cast

import pytest

from agentic.core.process.application import resume
from agentic.core.process.application.escalate import ESCALATED
from agentic.core.process.application.poll import AUTO_RESUMED
from agentic.core.process.application.ports import IssueComment
from agentic.core.process.domain import design_answer, task
from agentic.shared.configuration import Configuration
from tests.core.process.application.test_resume import paused
from tests.fakes import memory_ports

OPTIONS: Any = [
    {"letter": "A", "text": "Dense table", "references": ["r1"]},
    {"letter": "B", "text": "Cards", "references": []},
]
OWNER = "zeta"
RULE = "Owner's rule: every list is a table"


@pytest.fixture
def cfg(tmp_path):
    return Configuration(product_dir=tmp_path, owner_login=OWNER)


@pytest.fixture
def cfg_unset(tmp_path):
    return Configuration(product_dir=tmp_path)


def _question(number: int, **more: Any) -> Any:
    return {
        "number": number,
        "choice": f"choice {number}",
        "options": OPTIONS,
        "recommended": "A",
        "asked_commit": "c1",
        **more,
    }


def _asked(*questions: Any) -> dict[str, Any]:
    return paused(
        escalation_class="questions",
        design_cause="design_option",
        design_questions=list(questions or [_question(1)]),
    )


def _ports(*comments: tuple[str, str]):
    """The issue as `(author, body)` pairs after an `Escalated:` of the system's."""
    ports = memory_ports()
    ports.tracker.timestamped["GH-12"] = [
        IssueComment(body, f"2026-12-04T10:0{i}:00Z", author)
        for i, (author, body) in enumerate([("bot", f"{ESCALATED}the owner picks"), *comments])
    ]
    return ports


def _prepare(state, cfg, ports):
    return resume.prepare("GH-12", cast(task.TaskState, state), "checkpoint", cfg, ports)


def _questions(r: resume.Resumption) -> list[Any]:
    return r.resumed["design_questions"]


def test_the_owners_letter_resumes_and_records_it_at_the_runs_mark(cfg):
    state = _asked()
    r = _prepare(state, cfg, _ports((OWNER, "Design 1: B")))
    answer = _questions(r)[0]["answer"]
    assert (answer["letter"], answer["text"], answer["closed_by"]) == ("B", "Cards", "letter")
    assert answer["runs"] == design_answer.runs_mark(cast(task.TaskState, state))
    assert r.answer()["design_questions"] == _questions(r)
    assert r.resumed.get("design_cause") is None
    assert "Design 1: B" in r.resumed["sections"]["Human"]


def test_a_letter_from_another_author_waits_and_records_nothing(cfg):
    state = _asked()
    with pytest.raises(resume.WaitingOnHuman, match=r"Design <n>: <letter>"):
        _prepare(state, cfg, _ports(("someone", "Design 1: B")))
    assert "answer" not in state["design_questions"][0]


def test_with_no_owner_login_any_human_answers_and_a_silent_wait_names_the_setting(cfg_unset):
    r = _prepare(_asked(), cfg_unset, _ports(("someone", "Design 1: A")))
    assert _questions(r)[0]["answer"]["letter"] == "A"
    with pytest.raises(resume.WaitingOnHuman, match="AGENTIC_OWNER_LOGIN is unset"):
        _prepare(_asked(), cfg_unset, _ports(("someone", "thanks")))


def test_an_owner_login_set_wait_does_not_blame_the_setting(cfg):
    with pytest.raises(resume.WaitingOnHuman) as waiting:
        _prepare(_asked(), cfg, _ports())
    assert "AGENTIC_OWNER_LOGIN" not in str(waiting.value)


def test_the_owners_rule_after_the_last_escalation_closes_the_question(cfg):
    r = _prepare(_asked(), cfg, _ports((OWNER, RULE)))
    answer = _questions(r)[0]["answer"]
    assert (answer["letter"], answer["text"], answer["closed_by"]) == (None, None, "owner_rule")
    assert RULE in r.resumed["sections"]["Human"]


def test_an_owners_rule_from_another_author_does_not_close_it(cfg):
    with pytest.raises(resume.WaitingOnHuman):
        _prepare(_asked(), cfg, _ports(("someone", RULE)))


def test_an_owners_rule_from_before_the_last_escalation_does_not_close_it(cfg):
    ports = _ports()
    ports.tracker.timestamped["GH-12"] = [
        IssueComment(RULE, "2026-12-04T09:00:00Z", OWNER),
        IssueComment(f"{ESCALATED}asks again", "2026-12-04T10:00:00Z", "bot"),
        IssueComment(f"{AUTO_RESUMED}waited", "2026-12-04T10:01:00Z", "bot"),
    ]
    with pytest.raises(resume.WaitingOnHuman):
        _prepare(_asked(), cfg, ports)


def test_a_poller_comment_does_not_swallow_the_answer_before_it(cfg):
    ports = _ports((OWNER, "Design 1: A"), ("bot", f"{AUTO_RESUMED}waited"))
    assert _questions(_prepare(_asked(), cfg, ports))[0]["answer"]["letter"] == "A"


def test_a_malformed_reply_resumes_with_the_question_marked_and_still_open(cfg):
    r = _prepare(_asked(), cfg, _ports((OWNER, "design 1 - B")))
    question = _questions(r)[0]
    assert question["malformed"] is True and "answer" not in question
    assert design_answer.open_question(r.resumed) is not None


def test_a_second_resume_with_the_same_comments_after_the_re_escalation_waits(cfg):
    first = _prepare(_asked(), cfg, _ports((OWNER, "Design 1: Z")))
    again = _asked(*_questions(first))
    ports = _ports((OWNER, "Design 1: Z"))
    ports.tracker.timestamped["GH-12"].append(
        IssueComment(f"{ESCALATED}asks again", "2026-12-04T11:00:00Z", "bot")
    )
    with pytest.raises(resume.WaitingOnHuman):
        _prepare(again, cfg, ports)
    assert ports.tracker.comments == []


def test_a_number_with_no_open_question_is_refused_even_beside_a_valid_one(cfg):
    state = _asked()
    with pytest.raises(ValueError, match=r"design question 3"):
        _prepare(state, cfg, _ports((OWNER, "Design 1: B\nDesign 3: A")))
    assert "answer" not in state["design_questions"][0]


def test_a_number_already_answered_is_refused(cfg):
    done = _question(
        1, answer={"letter": "A", "text": "Dense table", "closed_by": "letter", "runs": 1}
    )
    with pytest.raises(ValueError, match=r"design question 1"):
        _prepare(_asked(done, _question(2)), cfg, _ports((OWNER, "Design 1: B\nDesign 2: A")))


def test_one_comment_answers_two_open_questions(cfg):
    r = _prepare(
        _asked(_question(1), _question(2)), cfg, _ports((OWNER, "Design 1: A\nDesign 2: B"))
    )
    assert [q["answer"]["letter"] for q in _questions(r)] == ["A", "B"]


@pytest.mark.parametrize("cause", ["design_option", "design_cap"])
def test_both_question_causes_resume_on_the_owners_letter(cfg, cause):
    state = {**_asked(), "design_cause": cause}
    r = _prepare(state, cfg, _ports((OWNER, "Design 1: A")))
    assert _questions(r)[0]["answer"]["letter"] == "A"
    assert design_answer.open_question(r.resumed) is None
    assert r.resumed.get("design_cause") is None
