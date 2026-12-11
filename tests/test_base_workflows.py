"""The one read of a revision's workflows (GH-1418): `workflow_texts`, which the plan check keeps
using unchanged, and `job_limits_at`, which drops the paths the caller names. Fake workspace, no
real git."""

from __future__ import annotations

from agentic.core.process.application import base_workflows
from tests.fakes import MemoryWorkspace, memory_ports

REV = "master0"
DIR = ".github/workflows"
A = f"{DIR}/a.yml"
B = f"{DIR}/b.yaml"

A_TEXT = "jobs:\n  unit:\n    timeout-minutes: 10\n    steps: []\n"
B_TEXT = "jobs:\n  web:\n    timeout-minutes: 20\n    steps: []\n"


class Workspace(MemoryWorkspace):
    def __init__(self, names: tuple[str, ...], texts: dict[str, str | None]):
        super().__init__()
        self.master_trees[REV] = tuple(f"{DIR}/{name}" for name in names)
        for path, text in texts.items():
            if text is not None:
                self.files[(REV, path)] = text


class UnreadableShow(Workspace):
    def show(self, ref: str, relative: str) -> str | None:
        raise OSError("disk gone")


def ports_of(workspace: MemoryWorkspace):
    return memory_ports(workspace=workspace)


def test_yml_and_yaml_workflows_are_kept_and_other_files_skipped():
    workspace = Workspace(
        ("a.yml", "b.yaml", "README.md"),
        {A: A_TEXT, B: B_TEXT, f"{DIR}/README.md": "# not a workflow"},
    )

    assert base_workflows.workflow_texts(ports_of(workspace), REV) == {A: A_TEXT, B: B_TEXT}


def test_a_workflow_show_cannot_read_is_left_out():
    workspace = Workspace(("a.yml", "b.yaml"), {A: A_TEXT})

    assert base_workflows.workflow_texts(ports_of(workspace), REV) == {A: A_TEXT}


def test_a_git_error_from_the_listing_gives_no_texts():
    assert base_workflows.workflow_texts(ports_of(Workspace((), {})), "unknown-rev") == {}


def test_an_os_error_from_show_gives_no_texts():
    workspace = UnreadableShow(("a.yml",), {A: A_TEXT})

    assert base_workflows.workflow_texts(ports_of(workspace), REV) == {}


def test_job_limits_at_reads_every_workflow_when_nothing_is_dropped():
    workspace = Workspace(("a.yml", "b.yaml"), {A: A_TEXT, B: B_TEXT})

    limits = base_workflows.job_limits_at(ports_of(workspace), REV, frozenset())

    assert limits == {"unit": 600, "web": 1200}


def test_job_limits_at_leaves_out_the_dropped_paths():
    workspace = Workspace(("a.yml", "b.yaml"), {A: A_TEXT, B: B_TEXT})

    limits = base_workflows.job_limits_at(ports_of(workspace), REV, frozenset({A}))

    assert limits == {"web": 1200}


def test_job_limits_at_gives_an_empty_mapping_on_a_git_error():
    workspace = Workspace(("a.yml",), {A: A_TEXT})

    assert base_workflows.job_limits_at(ports_of(workspace), "unknown-rev", frozenset()) == {}
