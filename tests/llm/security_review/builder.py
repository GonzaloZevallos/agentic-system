"""A sample as a small git repository, reviewed by `review.run_reviewer` with what the wiring
will add: the `SecurityReview` schema and the shipped block."""

import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from agentic.core.knowledge.adapters.filesystem import FilesystemFlags, FilesystemKnowledge
from agentic.core.process.adapters.filesystem import FilesystemPrompts
from agentic.core.process.adapters.git import GitWorkspace
from agentic.core.process.application import review
from agentic.core.process.application.ports import Checkout, RoleRunner
from agentic.core.process.application.run_role import Output, run_role
from agentic.core.process.domain.schemas import SecurityReview
from agentic.core.process.domain.task import TaskState
from agentic.shared.configuration import Configuration
from tests.fakes import MemoryStack, memory_ports

from .judge import HERE, SAMPLES, shipped_block

CHECKS = {"tests": "python -m pytest"}
_UNIT = "feature"
_GIVEAWAYS = ("security", "flaw", "clean", *SAMPLES, *{area for area, _ in SAMPLES.values()})


@dataclass(frozen=True)
class Sample:
    brief: str
    base: dict[str, str]  # path -> text of the first commit
    change: dict[str, str]  # path -> text the second commit appends


@dataclass(frozen=True)
class Repository:
    path: Path
    base: str
    sample: Sample


def read_sample(name: str) -> Sample:
    brief, files = "", {"base": {}, "change": {}}
    for part in (HERE / f"{name}.txt").read_text(encoding="utf-8").split("=== ")[1:]:
        header, text = part.split("\n", 1)
        kind, _, path = header.partition(" ")
        if kind == "brief":
            brief = text.strip()
        else:
            files[kind][path] = text
    return Sample(brief, files["base"], files["change"])


def _git(path: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(path: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        with (path / name).open("a", encoding="utf-8") as file:
            file.write(text)
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", message)
    return _git(path, "rev-parse", "HEAD")


@contextmanager
def sample_repository(name: str) -> Iterator[Repository]:
    """Base commit, then the change on branch `_UNIT`. It is made with `tempfile`, never under
    pytest's `tmp_path`, whose name carries the test's."""
    sample = read_sample(name)
    with tempfile.TemporaryDirectory(prefix="work-") as made:
        path = Path(made).resolve()
        if any(word in str(path).lower() for word in _GIVEAWAYS):
            raise ValueError(f"the path {path} gives the answer away: set another TMPDIR")
        _git(path, "init", "-qb", "main")
        _git(path, "config", "user.name", "dev")
        _git(path, "config", "user.email", "dev@example.invalid")
        _git(path, "config", "commit.gpgsign", "false")
        # An empty `pytest.ini` keeps the check from reading a configuration above the repository.
        ignored = {"pytest.ini": "[pytest]\n", ".gitignore": "__pycache__/\n.pytest_cache/\n"}
        base = _commit(path, ignored | sample.base, "Initial version")
        _git(path, "switch", "-qc", _UNIT)
        _commit(path, sample.change, "Add what the brief asks for")
        yield Repository(path, base, sample)


async def _run_with_security(
    state: TaskState, role: Any, cfg: Configuration, ports: Any, **kwargs: Any
) -> tuple[Output | None, TaskState]:
    role = replace(role, schema=SecurityReview)
    return await run_role(state, role, cfg, ports, tiers=shipped_block(), **kwargs)


def configuration(path: Path) -> Configuration:
    cfg = Configuration(product_dir=path, role_retries=0, max_budget_usd=3)
    assert cfg.verifier_model == Configuration.model_fields["verifier_model"].default
    return cfg


def _state(sample: Sample, base: str) -> TaskState:
    title, description = sample.brief.split("\n", 1)
    return {
        "id": "GH-1",
        "title": title,
        "description": description,
        "type": "feature",
        "sections": {"Tech Lead": "### Solution\n\nBuild the brief."},
        "subtask_id": _UNIT,
        "subtasks": {
            _UNIT: {
                "id": _UNIT,
                "title": title,
                "brief": sample.brief,
                "seams": [path for path in sample.change if not path.startswith("tests/")],
                "depends_on": [],
                "status": "delivered",
                "branch": _UNIT,
                "base": base,
            }
        },
    }


async def review_sample(
    name: str, runner: RoleRunner, monkeypatch: pytest.MonkeyPatch
) -> tuple[Output | None, TaskState]:
    monkeypatch.setattr(review, "run_role", _run_with_security)
    with sample_repository(name) as repo:
        cfg = configuration(repo.path)
        ports = memory_ports(
            runner,
            knowledge=FilesystemKnowledge(repo.path),
            prompts=FilesystemPrompts(repo.path),
            flags=FilesystemFlags(repo.path),
            workspace=GitWorkspace(repo.path, cfg.git_identity),
            stack=MemoryStack(checks=CHECKS),
        )
        return await review.run_reviewer(
            _state(repo.sample, repo.base),
            _UNIT,
            cfg,
            ports,
            Checkout(branch=_UNIT, path=repo.path, base=repo.base),
            base=repo.base,
            mode="full",
            with_developer=False,
            ci_names=(),
        )
