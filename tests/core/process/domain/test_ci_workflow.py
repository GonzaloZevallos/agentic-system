"""Which names a check run can carry, read from a product's workflows (GH-485). Pure: the
texts come in, a verdict on `ci_required` names comes out. A matrix job's id names all its
expansions (GH-535, `ci.matches`); only the id of a job with another literal `name:` is refused."""

import pytest

from agentic.core.process.domain import ci_workflow

CI = """
name: CI
on: [push]
jobs:
  checks:
    runs-on: ubuntu-latest
    steps: [{run: make}]
  lint:
    name: Lint
    runs-on: ubuntu-latest
    steps: [{run: make lint}]
  e2e:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        shard: [1, 2, 3, 4]
    steps: [{run: make e2e}]
  ci-ok:
    needs: [checks, e2e]
    if: always()
    runs-on: ubuntu-latest
    steps: [{run: "true"}]
"""


def _names(text: str = CI, path: str = ".github/workflows/ci.yml"):
    found = ci_workflow.check_run_names({path: text})
    assert found is not None
    return found


def test_a_plain_job_is_carried_under_its_id_and_a_named_one_under_its_name():
    names = _names()
    assert {"checks", "ci-ok", "Lint"} <= names.carriable
    assert "lint" not in names.carriable


def test_a_matrix_job_id_is_carried_and_no_wrong_id():
    names = _names()
    assert "e2e" in names.carriable
    assert "e2e" not in names.wrong_ids


def test_a_matrix_job_with_a_literal_name_is_carried_under_the_name_and_its_id_is_refused():
    text = "jobs:\n  e2e:\n    name: End to end\n    strategy:\n      matrix:\n        n: [1]\n"
    names = _names(text)
    assert "End to end" in names.carriable and "e2e" not in names.carriable
    assert (names.wrong_ids["e2e"].reason, names.wrong_ids["e2e"].literal_name) == (
        "named",
        "End to end",
    )


def test_refusals_accept_a_matrix_id_and_refuse_a_named_id_and_an_unknown_name():
    names = _names()
    reasons = ci_workflow.refusals(["e2e", "lint", "pytest"], names, (), frozenset())
    assert len(reasons) == 2
    assert "`lint`" in reasons[0] and "named `Lint`" in reasons[0]
    assert "`pytest`" in reasons[1] and "`e2e`" in reasons[1]  # the known names list it


def test_a_job_whose_name_differs_from_its_id_is_a_wrong_id_that_gives_the_name():
    wrong = _names().wrong_ids["lint"]
    assert (wrong.reason, wrong.literal_name) == ("named", "Lint")


def test_a_name_that_equals_the_id_is_carried_and_no_wrong_id():
    names = _names("jobs:\n  web:\n    name: web\n    steps: []\n")
    assert names.carriable == {"web"} and not names.wrong_ids


def test_a_reusable_workflow_or_a_name_expression_makes_the_workflows_undecidable():
    reusable = _names("jobs:\n  call:\n    uses: ./.github/workflows/other.yml\n")
    expression = _names("jobs:\n  a:\n    name: ${{ inputs.label }}\n    steps: []\n")
    assert reusable.undecidable and "call" not in reusable.wrong_ids
    assert expression.undecidable and "a" not in expression.wrong_ids


def test_unreadable_yaml_or_no_jobs_answers_none_never_an_exception():
    assert ci_workflow.check_run_names({"a.yml": "jobs: [unclosed"}) is None
    assert ci_workflow.check_run_names({"a.yml": "name: x\n"}) is None
    assert ci_workflow.check_run_names({}) is None


def test_several_workflows_are_read_together_and_each_job_keeps_its_file():
    other = "jobs:\n  web:\n    steps: []\n"
    found = ci_workflow.check_run_names({".github/workflows/ci.yml": CI, "w.yml": other})
    assert found is not None
    assert "web" in found.carriable and "checks" in found.carriable
    assert found.wrong_ids["lint"].file == ".github/workflows/ci.yml"


# GH-1416: `job_limits`, the job-level `timeout-minutes` of each check-run name, in seconds.
PATH = ".github/workflows/ci.yml"
OTHER = ".github/workflows/other.yml"


def _workflow(*jobs: str) -> str:
    return "name: W\non: [push]\njobs:\n" + "\n".join(jobs) + "\n"


def _job(job_id: str, *lines: str) -> str:
    body = "\n".join(f"    {line}" for line in ("runs-on: ubuntu-latest", *lines))
    return f"  {job_id}:\n{body}"


def _limits(text: str, path: str = PATH, touched: frozenset[str] = frozenset()):
    return ci_workflow.job_limits({path: text}, touched)


def test_a_job_level_timeout_is_read_in_seconds_under_the_name_or_the_id():
    text = _workflow(
        _job("unit", "timeout-minutes: 30"),
        _job("lint", "name: Lint", "timeout-minutes: 5"),
    )
    assert _limits(text) == {"unit": 1800, "Lint": 300}


def test_a_float_is_rounded_to_whole_seconds():
    assert _limits(_workflow(_job("unit", "timeout-minutes: 1.5"))) == {"unit": 90}


@pytest.mark.parametrize(
    "value", ["${{ inputs.minutes }}", "true", '"30"', "0", "-5", "null"], ids=str
)
def test_a_value_that_is_not_a_positive_number_is_unknown(value):
    assert _limits(_workflow(_job("unit", f"timeout-minutes: {value}"))) == {"unit": None}


def test_an_absent_timeout_or_one_set_only_on_a_step_is_unknown():
    text = _workflow(
        _job("plain"),
        _job("stepped", "steps:", "  - run: make", "    timeout-minutes: 10"),
    )
    assert _limits(text) == {"plain": None, "stepped": None}


def test_yaml_that_does_not_parse_or_has_no_jobs_gives_nothing():
    assert _limits("jobs: [unclosed") == {}
    assert _limits("name: W\non: [push]\n") == {}
    broken = {PATH: _workflow(_job("unit", "timeout-minutes: 3")), OTHER: "jobs: [unclosed"}
    assert ci_workflow.job_limits(broken, frozenset()) == {}


def test_one_name_in_two_workflows_keeps_equal_limits_and_loses_different_ones():
    same = {
        PATH: _workflow(_job("unit", "timeout-minutes: 3")),
        OTHER: _workflow(_job("unit", "timeout-minutes: 3")),
    }
    assert ci_workflow.job_limits(same, frozenset()) == {"unit": 180}
    different = {
        PATH: _workflow(_job("unit", "timeout-minutes: 3")),
        OTHER: _workflow(_job("unit", "timeout-minutes: 4")),
    }
    assert ci_workflow.job_limits(different, frozenset()) == {"unit": None}
    third = {**different, "c": _workflow(_job("unit", "timeout-minutes: 3"))}
    assert ci_workflow.job_limits(third, frozenset()) == {"unit": None}


def test_every_job_of_a_touched_file_is_unknown_even_if_another_file_declares_it():
    texts = {
        PATH: _workflow(_job("unit", "timeout-minutes: 3"), _job("lint", "timeout-minutes: 4")),
        OTHER: _workflow(_job("unit", "timeout-minutes: 3")),
    }
    assert ci_workflow.job_limits(texts, frozenset({PATH})) == {"unit": None, "lint": None}
    assert ci_workflow.job_limits(texts, frozenset({".github/workflows/x.yml"})) == {
        "unit": 180,
        "lint": 240,
    }


def test_a_reusable_workflow_job_and_an_expression_name_are_left_out():
    text = _workflow(
        _job("reuse", "uses: ./.github/workflows/x.yml", "timeout-minutes: 3"),
        _job("matrixed", "name: 'tests ${{ matrix.os }}'", "timeout-minutes: 3"),
        _job("unit", "timeout-minutes: 3"),
    )
    assert _limits(text) == {"unit": 180}
