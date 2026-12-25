"""GH-1248: `regenerate` over a real git repository and a bare origin -- `GitWorkspace` probes,
merges, commits and pushes, `ShellCommands` runs `docs.generate` and the checks, `GitStack` reads
the `docs` block at the task's base. A fake cannot show that the regeneration commit holds only
docs paths, that a merge conflicts the way the probe said, or that `review_scope` reads the pushed
commit as a regeneration."""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path

from agentic.core.knowledge.adapters.git import GitStack
from agentic.core.process.adapters.filesystem import FilesystemTaskDocuments
from agentic.core.process.adapters.git.workspace import GitWorkspace
from agentic.core.process.application import resume, review_scope
from agentic.core.process.application.landing_regenerate import regenerate
from agentic.core.process.domain import rules
from agentic.shared.configuration import Configuration
from tests.fakes import heal_arguments, memory_ports, real_commands

# One line: it writes the generated doc and, beside it, a file outside `docs.paths`.
GENERATE = 'printf "generated\\n" > docs/gen/a.md && printf "stray\\n" > stray.txt'
STACK = f"""product: demo
checks:
  tests: 'test -f docs/gen/a.md'
docs:
  generate: '{GENERATE}'
  paths: ["docs/gen/**"]
"""
AT = "2026-11-28T10:00:00+00:00"


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_a_docs_only_conflict_is_regenerated_on_top_of_the_merge_and_read_as_carried(
    tmp_path: Path,
) -> None:
    origin, product = tmp_path / "origin.git", tmp_path / "product"
    git("init", "-q", "--bare", "-b", "master", str(origin), cwd=tmp_path)
    git("clone", "-q", str(origin), str(product), cwd=tmp_path)
    (product / ".agentic").mkdir()
    (product / ".agentic/stack.yaml").write_text(STACK)
    (product / "docs/gen").mkdir(parents=True)
    (product / "docs/gen/a.md").write_text("base\n")
    git("add", "-A", cwd=product)
    git("commit", "-q", "-m", "v0", cwd=product)
    git("push", "-q", "-u", "origin", "HEAD:master", cwd=product)
    git("branch", "-q", "--set-upstream-to=origin/master", cwd=product)
    cfg = Configuration(product_dir=product, run_registry_dir=tmp_path / "registry")
    ports = dataclasses.replace(
        memory_ports(),
        workspace=GitWorkspace(product, cfg.git_identity, **heal_arguments(product)),
        stack=GitStack(product),
        commands=real_commands(),
        documents=FilesystemTaskDocuments(product),
    )
    checkout = ports.workspace.task_checkout("GH-5")
    (checkout.path / "docs/gen/a.md").write_text("feature\n")
    git("commit", "-q", "-am", "feature", cwd=checkout.path)
    head = git("rev-parse", "HEAD", cwd=checkout.path)
    ports.workspace.push(checkout.branch)
    (product / "docs/gen/a.md").write_text("master\n")
    git("commit", "-q", "-am", "master regenerates", cwd=product)
    git("push", "-q", "origin", "HEAD:master", cwd=product)
    upstream = git("rev-parse", "HEAD", cwd=product)
    ports.documents.save(
        {
            "id": "GH-5",
            "title": "t",
            "description": "d",
            "status": "ready_for_review",
            "subtasks": {"only": {"id": "only", "status": "approved", "reviewed_head": head}},
        }
    )
    state = resume.load_document("GH-5", ports)

    outcome = regenerate(ports, cfg, state, head, upstream, clock=lambda: AT, log=lambda line: None)

    path = checkout.path
    assert outcome == "regenerated"
    regeneration = git("rev-parse", "HEAD", cwd=path)
    merge = git("rev-parse", "HEAD~1", cwd=path)
    assert git("rev-list", "--parents", "-n1", merge, cwd=path).split() == [merge, head, upstream]
    assert git("rev-parse", f"{regeneration}^", cwd=path) == merge
    touched = git("diff-tree", "--no-commit-id", "--name-only", "-r", regeneration, cwd=path)
    assert touched.splitlines() == ["docs/gen/a.md"]
    assert git("show", f"{regeneration}:docs/gen/a.md", cwd=path) == "generated"
    assert git("ls-files", "stray.txt", cwd=path) == ""  # generate's other file is never committed
    assert git("rev-parse", f"refs/heads/{checkout.branch}", cwd=origin) == regeneration
    saved = resume.load_document("GH-5", ports)
    (row,) = saved["reintegrations"]
    assert row["mode"] == "mechanical" and row["cause"] == "regenerated"
    assert row["regeneration"] == regeneration and row["upstream"] == upstream
    assert (path / ".git").exists() and not (path / ".git/MERGE_HEAD").exists()
    verdict, tip = review_scope.scope_of(saved, "only", regeneration, path, ports)
    assert (verdict.scope, verdict.cause) == ("carried", "regenerated")
    assert tip == head
    assert rules.task_branch("GH-5") == checkout.branch
