"""`Tracker.ci_answers` on `GhTracker` over recorded `gh` answers, and the port's contract on the
adapter and the fake alike (GH-1321).

The bodies are written by hand to the shape of `_PULL_REQUEST_CI_QUERY` under aliases `pr<i>`:
no role of the run has `gh` to record a real one. The `errors` shape with a `pr<i>` path segment
was never observed in a real response; the whole-group fallback is its backstop."""

import json
import subprocess
from pathlib import Path

import pytest

from agentic.core.process.adapters.github import GhTracker
from agentic.core.process.application.ports import Tracker
from agentic.core.process.domain.ci import CiReport, CiUnreadable
from agentic.core.process.domain.presubmit import ApiBreakLine
from tests.fakes import MemoryTracker

UNREADABLE = CiUnreadable("gh_unreadable")
RATE_LIMITED_STDERR = "gh: API rate limit exceeded (HTTP 403)"


def _url(number: int) -> str:
    return f"https://github.com/o/r/pull/{number}"


def _oid(number: int) -> str:
    return f"{number:040x}"


def _check(name: str, conclusion: str = "SUCCESS") -> dict:
    return {
        "__typename": "CheckRun",
        "id": f"id-{name}",
        "name": name,
        "status": "COMPLETED",
        "conclusion": conclusion,
        "detailsUrl": "https://github.com/o/r/actions/runs/1/job/2",
    }


def _alias(number: int, *, checks=None, more: bool = False, commit: object = ...) -> object:
    """The `pullRequest` node of PR `number`: its head is `_oid(number)`."""
    contexts = {
        "nodes": [_check("unit")] if checks is None else checks,
        "pageInfo": {"hasNextPage": more, "endCursor": "c1"},
    }
    if commit is ...:
        commit = {"oid": _oid(number), "statusCheckRollup": {"contexts": contexts}}
    return {
        "createdAt": "2026-11-01T10:00:00Z",
        "baseRefName": "master",
        "headRefOid": _oid(number),
        "commits": {"nodes": [{"commit": commit}]},
    }


def _error(alias: str, message: str = "Could not resolve to a PullRequest") -> dict:
    return {"message": message, "path": ["repository", alias], "type": "NOT_FOUND"}


def _batch(aliases: dict[str, object], errors: list | None = None, data: object = ...) -> str:
    body: dict = {"data": {"repository": aliases} if data is ... else data}
    if errors is not None:
        body["errors"] = errors
    return json.dumps(body)


def _group(numbers: list[int]) -> str:
    """A whole answer for `numbers`, aliased `pr0`, `pr1`, ... as the query numbers them."""
    return _batch({f"pr{i}": _alias(n) for i, n in enumerate(numbers)})


def _live(number: int, node: object = ...) -> str:
    node = _alias(number) if node is ... else node
    return json.dumps({"data": {"repository": {"pullRequest": node}}})


def _exit_one() -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(1, ["gh"], output="", stderr="boom")


def _rate_limited() -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(1, ["gh"], output="", stderr=RATE_LIMITED_STDERR)


class _Gh:
    """A `Run` that plays `steps` in order: an exception is raised, a string is stdout."""

    def __init__(self, *steps: object) -> None:
        self.steps = list(steps)
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        if not self.steps:
            raise AssertionError(f"an unexpected gh call: {args}")
        step = self.steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        return subprocess.CompletedProcess(args, 0, step, "")

    @property
    def batched(self) -> list[list[str]]:
        return [c for c in self.calls if any("pr0: pullRequest" in str(a) for a in c)]

    @property
    def lives(self) -> list[list[str]]:
        return [c for c in self.calls if any(str(a).startswith("number=") for a in c)]

    @staticmethod
    def aliases_in(call: list[str]) -> int:
        return sum(str(a).count(": pullRequest(number:") for a in call)


def _tracker(run, api_break_line=lambda: None) -> GhTracker:
    return GhTracker(Path("/p"), run, api_break_line=api_break_line)


def _numbers(count: int, first: int = 1) -> list[int]:
    return list(range(first, first + count))


def _is_report_of(answer: object, number: int) -> bool:
    return isinstance(answer, CiReport) and answer.head_sha == _oid(number)


def test_eleven_numbers_are_two_calls_of_ten_aliases_and_one():
    numbers = _numbers(11)
    run = _Gh(_group(numbers[:10]), _group(numbers[10:]))
    answer = _tracker(run).ci_reports([_url(n) for n in numbers])
    assert [run.aliases_in(c) for c in run.calls] == [10, 1]
    assert list(answer) == [_url(n) for n in numbers]
    assert all(_is_report_of(answer[_url(n)], n) for n in numbers)


def test_a_group_asks_for_the_first_page_of_each_pull_request_under_its_own_alias():
    run = _Gh(_group([7, 9]))
    _tracker(run).ci_reports([_url(7), _url(9)])
    [call] = run.calls
    query = next(a for a in call if str(a).startswith("query="))
    assert "pr0: pullRequest(number: 7)" in query and "pr1: pullRequest(number: 9)" in query
    assert "commits(last: 1)" in query and "contexts(first: 100)" in query
    assert "checkSuites(first: 50)" in query and "endCursor" in query
    assert "owner={owner}" in call and "repo={repo}" in call


def test_an_error_on_one_alias_reads_that_number_live_and_keeps_the_other_nine_as_recorded():
    numbers = _numbers(10)
    aliases = {f"pr{i}": _alias(n) for i, n in enumerate(numbers)}
    aliases["pr3"] = None
    run = _Gh(_batch(aliases, [_error("pr3")]), _live(4))
    answer = _tracker(run).ci_reports([_url(n) for n in numbers])
    assert len(run.calls) == 2 and "number=4" in run.lives[0]
    assert all(_is_report_of(answer[_url(n)], n) for n in numbers)
    recorded = _tracker(_Gh(_live(1))).ci_report(_url(1))
    assert answer[_url(1)] == recorded


def test_an_alias_with_an_error_and_a_node_goes_live_whatever_its_node():
    aliases = {"pr0": _alias(1), "pr1": _alias(2)}
    run = _Gh(_batch(aliases, [_error("pr1")]), _live(2))
    answer = _tracker(run).ci_reports([_url(1), _url(2)])
    assert len(run.lives) == 1 and "number=2" in run.lives[0]
    assert all(_is_report_of(answer[_url(n)], n) for n in (1, 2))


def test_an_error_that_names_no_alias_sends_the_whole_group_live():
    errors = [{"message": "Something went wrong", "path": ["repository"]}]
    whole = {f"pr{i}": _alias(n) for i, n in enumerate([1, 2, 3])}
    run = _Gh(_batch(whole, errors), _live(1), _live(2), _live(3))
    answer = _tracker(run).ci_reports([_url(n) for n in (1, 2, 3)])
    assert len(run.batched) == 1 and len(run.lives) == 3
    assert all(_is_report_of(answer[_url(n)], n) for n in (1, 2, 3))


@pytest.mark.parametrize("data", [None, [1], {"repository": None}, {"repository": "x"}])
def test_errors_with_data_that_is_not_a_repository_object_send_the_whole_group_live(data):
    errors = [_error("pr0")]
    run = _Gh(_batch({}, errors, data=data), _live(1), _live(2))
    answer = _tracker(run).ci_reports([_url(1), _url(2)])
    assert len(run.lives) == 2
    assert all(_is_report_of(answer[_url(n)], n) for n in (1, 2))


def test_a_checks_page_that_is_cut_reads_that_number_alone_live():
    aliases = {"pr0": _alias(1), "pr1": _alias(2, more=True), "pr2": _alias(3)}
    run = _Gh(_batch(aliases), _live(2))
    answer = _tracker(run).ci_reports([_url(n) for n in (1, 2, 3)])
    assert len(run.calls) == 2 and "number=2" in run.lives[0]
    assert all(_is_report_of(answer[_url(n)], n) for n in (1, 2, 3))


@pytest.mark.parametrize(
    "node",
    [
        None,
        "x",
        {"createdAt": "t"},
        _alias(2, commit=None),
        _alias(2, commit={"statusCheckRollup": None}),
    ],
    ids=["null", "string", "no-commits", "null-commit", "no-oid"],
)
def test_a_null_or_unreadable_alias_reads_that_number_alone_live(node):
    aliases = {"pr0": _alias(1), "pr1": node}
    run = _Gh(_batch(aliases), _live(2))
    answer = _tracker(run).ci_reports([_url(1), _url(2)])
    assert len(run.lives) == 1 and "number=2" in run.lives[0]
    assert _is_report_of(answer[_url(1)], 1) and _is_report_of(answer[_url(2)], 2)


def test_a_non_zero_gh_exit_sends_that_group_alone_to_live_reads():
    numbers = _numbers(11)
    live = [_live(n) for n in numbers[:10]]
    run = _Gh(_exit_one(), *live, _group(numbers[10:]))
    answer = _tracker(run).ci_reports([_url(n) for n in numbers])
    assert len(run.batched) == 2 and len(run.lives) == 10 and len(run.calls) == 12
    assert all(_is_report_of(answer[_url(n)], n) for n in numbers)


def test_a_body_gh_prints_that_is_not_json_sends_the_group_live():
    run = _Gh("not json", _live(1))
    answer = _tracker(run).ci_reports([_url(1)])
    assert len(run.lives) == 1 and _is_report_of(answer[_url(1)], 1)


def test_a_missing_gh_is_unavailable_for_a_live_read_after_the_group_fell_back():
    run = _Gh(_exit_one(), FileNotFoundError("gh"))
    answer = _tracker(run).ci_reports([_url(1)])
    assert answer[_url(1)] == CiUnreadable("gh_unavailable")


@pytest.mark.parametrize(
    "step",
    [
        pytest.param(_rate_limited(), id="tracker-rate-limited"),
        pytest.param(
            json.dumps({"errors": [{"type": "RATE_LIMITED", "message": "API rate limit"}]}),
            id="rate-limited-body",
        ),
        pytest.param(
            json.dumps(
                {
                    "data": {"repository": {"pr0": None}},
                    "errors": [
                        _error("pr0"),
                        {"message": "x", "extensions": {"code": "RATE_LIMITED"}},
                    ],
                }
            ),
            id="rate-limited-among-alias-errors",
        ),
    ],
)
def test_a_rate_limit_on_the_group_call_makes_every_reference_unreadable_after_one_call(step):
    numbers = _numbers(11)
    run = _Gh(step)
    answer = _tracker(run).ci_reports([_url(n) for n in numbers])
    assert len(run.calls) == 1
    assert list(answer) == [_url(n) for n in numbers]
    assert all(value == UNREADABLE for value in answer.values())


def test_a_rate_limit_inside_the_first_fallback_read_stops_the_rest_of_the_call():
    numbers = _numbers(11)
    run = _Gh(_exit_one(), _rate_limited())
    answer = _tracker(run).ci_reports([_url(n) for n in numbers])
    assert len(run.calls) == 2 and len(run.batched) == 1
    assert len(answer) == 11 and all(value == UNREADABLE for value in answer.values())


def test_a_rate_limit_in_a_later_fallback_keeps_the_entries_already_built():
    numbers = _numbers(11)
    aliases = {f"pr{i}": _alias(n) for i, n in enumerate(numbers[:10])}
    aliases["pr3"] = None
    aliases["pr5"] = None
    run = _Gh(_batch(aliases, [_error("pr3"), _error("pr5")]), _live(4), _rate_limited())
    answer = _tracker(run).ci_reports([_url(n) for n in numbers])
    assert len(run.calls) == 3
    unreadable = {n for n in numbers if answer[_url(n)] == UNREADABLE}
    assert unreadable == {6, 11}  # the number of pr5 and the group never asked
    assert all(_is_report_of(answer[_url(n)], n) for n in numbers if n not in unreadable)


def test_a_rate_limit_body_inside_a_fallback_read_stops_the_call_too():
    limited = json.dumps({"errors": [{"type": "RATE_LIMITED", "message": "x"}]})
    run = _Gh(_exit_one(), limited)
    answer = _tracker(run).ci_reports([_url(1), _url(2)])
    assert len(run.calls) == 2
    assert all(value == UNREADABLE for value in answer.values())


def test_a_bare_number_is_unreadable_without_a_call_and_a_url_is_read():
    run = _Gh(_group([12]))
    answer = _tracker(run).ci_reports(["12", _url(12)])
    assert list(answer) == ["12", _url(12)] and len(run.calls) == 1
    assert answer["12"] == UNREADABLE and _is_report_of(answer[_url(12)], 12)


def test_references_naming_the_same_number_share_one_read_and_one_report():
    other = "https://github.com/x/y/pull/12"
    run = _Gh(_group([12]))
    answer = _tracker(run).ci_reports([_url(12), other, _url(12)])
    assert list(answer) == [_url(12), other] and run.aliases_in(run.calls[0]) == 1
    assert answer[_url(12)] is answer[other] and isinstance(answer[other], CiReport)


def test_an_empty_request_makes_no_call_and_answers_nothing():
    run = _Gh()
    assert _tracker(run).ci_reports([]) == {} and run.calls == []


def test_numbers_are_grouped_in_first_appearance_order():
    run = _Gh(_group([5, 3]))
    _tracker(run).ci_reports([_url(5), _url(3), _url(5)])
    query = next(a for a in run.calls[0] if str(a).startswith("query="))
    assert query.index("pr0: pullRequest(number: 5)") < query.index("pr1: pullRequest(number: 3)")


DECLARED = ApiBreakLine("Breaking-API:", "docs", "api_breaks")


class _WithSteps(_Gh):
    """`_Gh` whose steps query (by its `id=` field) is answered apart from the plays."""

    def __init__(self, steps_answer: str, *steps: object) -> None:
        super().__init__(*steps)
        self.steps_answer = steps_answer
        self.step_calls: list[list[str]] = []

    def __call__(self, args, **kwargs):
        if any(str(a).startswith("id=") for a in args):
            self.calls.append(list(args))
            self.step_calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, self.steps_answer, "")
        return super().__call__(args, **kwargs)


_STEPS = json.dumps(
    {
        "data": {
            "node": {
                "steps": {
                    "nodes": [
                        {"name": "Set up job", "conclusion": "SUCCESS"},
                        {"name": "api_breaks", "conclusion": "FAILURE"},
                    ],
                    "pageInfo": {"hasNextPage": False},
                }
            }
        }
    }
)


def _red_docs(number: int) -> object:
    return _alias(number, checks=[_check("docs", "FAILURE"), _check("tests")])


def test_a_red_api_break_line_alias_costs_one_batched_call_and_one_steps_call():
    run = _WithSteps(_STEPS, _batch({"pr0": _red_docs(1), "pr1": _alias(2)}))
    answer = _tracker(run, lambda: DECLARED).ci_reports([_url(1), _url(2)])
    assert len(run.batched) == 1 and len(run.step_calls) == 1 and len(run.calls) == 2
    assert "id=id-docs" in run.step_calls[0]
    report = answer[_url(1)]
    assert isinstance(report, CiReport)
    assert {c.name: c.failed_step for c in report.checks} == {"docs": "api_breaks", "tests": None}


@pytest.mark.parametrize(
    "node",
    [
        _alias(1),
        _alias(1, commit=None),
        _alias(1, commit={"statusCheckRollup": None}),
        _red_docs(1),
    ],
    ids=["good", "unreadable-commit", "no-oid", "red-api-break-line-with-steps"],
)
def test_a_batched_report_equals_the_one_ci_report_reads_for_the_same_head(node):
    batched = _WithSteps(_STEPS, _batch({"pr0": node}), _live(1, node))
    single = _WithSteps(_STEPS, _live(1, node))
    got = _tracker(batched, lambda: DECLARED).ci_reports([_url(1)])[_url(1)]
    assert got == _tracker(single, lambda: DECLARED).ci_report(_url(1))


def test_ci_report_after_ci_reports_reads_live_and_never_from_the_earlier_answer():
    run = _Gh(_group([1]), _live(1, _alias(1, checks=[_check("unit", "FAILURE")])))
    tracker = _tracker(run)
    first = tracker.ci_reports([_url(1)])[_url(1)]
    second = tracker.ci_report(_url(1))
    assert isinstance(first, CiReport) and isinstance(second, CiReport)
    assert first.checks != second.checks and len(run.lives) == 1


def _adapter(references: list[str]) -> Tracker:
    numbers = list(dict.fromkeys(int(r.rsplit("/", 1)[1]) for r in references if "/pull/" in r))
    return _tracker(_Gh(_group(numbers)))


def _fake(references: list[str]) -> Tracker:
    tracker = MemoryTracker()
    tracker.ci_answers = {
        r: _tracker(_Gh(_live(int(r.rsplit("/", 1)[1])))).ci_report(r)
        for r in references
        if "/pull/" in r
    }
    return tracker


@pytest.mark.parametrize("make", [_adapter, _fake], ids=["adapter", "fake"])
@pytest.mark.parametrize(
    "references",
    [
        [_url(1), _url(2)],
        [_url(2), "junk", _url(1), "12"],
        [_url(1), _url(1), "https://github.com/x/y/pull/1"],
        [],
    ],
    ids=["two", "with-unreadable", "same-number", "empty"],
)
def test_ci_reports_answers_one_entry_per_requested_reference_and_no_other_key(make, references):
    answer = make(references).ci_reports(references)
    assert set(answer) == set(references)
    assert all(isinstance(value, CiReport | CiUnreadable) for value in answer.values())
    for reference in references:
        if "/pull/" not in reference:
            assert answer[reference] == UNREADABLE
