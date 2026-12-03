"""The design direction on a real temporary git repo: the design block it joins, the committed
bytes `GitDesignDirectionReader` reads, the preamble that carries it, and the 300-line cap it
falls under as a criteria document."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agentic.core.knowledge.adapters.filesystem.knowledge import FilesystemKnowledge
from agentic.core.knowledge.adapters.git import design_direction_reader
from agentic.core.knowledge.adapters.git.design_direction_reader import (
    GitDesignDirectionReader,
    _git_env,
)
from agentic.core.knowledge.domain import design_direction, knowledge
from agentic.core.knowledge.domain.design_direction import DESIGN_DIRECTION, MOODBOARD_DIR
from agentic.core.process.adapters.git import GitWorkspace
from agentic.core.process.application import preflight
from agentic.core.process.application.ports import DesignDirectionUnreadable
from agentic.core.process.application.run_role import preamble
from agentic.core.process.domain.roles import UX_LEAD
from agentic.shared.configuration import Configuration
from tests.fakes import memory_ports

IDENTITY = Configuration(product_dir=Path("/tmp/p")).git_identity
STANDARDS_TEXT = "# Design\n\nNo gradients.\n"
STANDARDS_BLOCK = (
    f"## Design standards\n\n`DESIGN_STANDARDS.md`:\n\n````markdown\n{STANDARDS_TEXT.strip()}\n````"
)
DIRECTION_TEXT = "## Concepto\n\nCalm and dense.\n"
MOODBOARD = MOODBOARD_DIR.rstrip("/")


def git(repo: Path, *args: str, stdin: bytes | None = None) -> str:
    """Git for the fixture, deaf to the machine's own configuration."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=master",
            *args,
        ],
        cwd=repo,
        input=stdin,
        capture_output=True,
        env=env,
        check=True,
    )
    return result.stdout.decode().strip()


def commit(repo: Path, files: dict[str, bytes | str], message: str = "c") -> str:
    for name, content in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message, "--allow-empty")
    return git(repo, "rev-parse", "HEAD")


def commit_index(repo: Path, rows: list[tuple[str, bytes]]) -> str:
    """A commit that adds exactly `rows` (mode, path) through the index, with no working file:
    how a tree of hundreds of entries, a symlink or a non-UTF-8 name is built."""
    blob = git(repo, "hash-object", "-w", "--stdin", stdin=b"x\n")
    index = b"".join(f"{mode} {blob}\t".encode() + path + b"\n" for mode, path in rows)
    git(repo, "update-index", "--add", "--index-info", stdin=index)
    git(repo, "commit", "-q", "-m", "tree")
    return git(repo, "rev-parse", "HEAD")


def moodboard_rows(regular: int, symlinks: int = 0) -> list[tuple[str, bytes]]:
    rows = [("100644", f"{MOODBOARD}/f{i:04}.png".encode()) for i in range(regular)]
    rows += [("120000", f"{MOODBOARD}/l{i:04}.png".encode()) for i in range(symlinks)]
    return rows


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    return tmp_path


def refusal(repo: Path, commit_id: str) -> DesignDirectionUnreadable:
    with pytest.raises(DesignDirectionUnreadable) as caught:
        GitDesignDirectionReader(repo).read(commit_id)
    return caught.value


# --- design_block: the pure composition -------------------------------------------------


def test_design_block_has_four_cases() -> None:
    fenced_direction = knowledge.fenced(DESIGN_DIRECTION, "D")
    standards = knowledge.fenced(knowledge.DESIGN_STANDARDS, "S")
    assert knowledge.design_block(None, None) == ""
    assert knowledge.design_block("S", None) == f"{knowledge.DESIGN_HEADING}\n\n{standards}"
    assert knowledge.design_block("S", "D") == (
        f"{knowledge.DESIGN_HEADING}\n\n{standards}\n\n{fenced_direction}"
    )
    assert knowledge.design_block(None, "D") == f"{knowledge.DESIGN_HEADING}\n\n{fenced_direction}"


# --- FilesystemKnowledge.design and the preamble ----------------------------------------


def test_the_block_is_empty_for_a_product_without_the_standards(repo: Path) -> None:
    commit(repo, {"README.md": "x"})
    assert FilesystemKnowledge(repo).design(repo) == ""


def test_the_block_is_byte_identical_with_the_standards_only(repo: Path) -> None:
    commit(repo, {"DESIGN_STANDARDS.md": STANDARDS_TEXT})
    assert FilesystemKnowledge(repo).design(repo) == STANDARDS_BLOCK


def test_a_committed_direction_file_changes_nothing_when_no_direction_is_passed(
    repo: Path,
) -> None:
    commit(repo, {"DESIGN_STANDARDS.md": STANDARDS_TEXT, DESIGN_DIRECTION: DIRECTION_TEXT})
    ports = memory_ports(knowledge=FilesystemKnowledge(repo))
    assert (repo / DESIGN_DIRECTION).is_file()
    assert FilesystemKnowledge(repo).design(repo) == STANDARDS_BLOCK
    assert preamble(UX_LEAD, ports, repo)[1] == STANDARDS_BLOCK


def test_a_direction_without_the_standards_emits_the_heading_and_the_direction(
    repo: Path,
) -> None:
    commit(repo, {"README.md": "x"})
    block = FilesystemKnowledge(repo).design(repo, direction=DIRECTION_TEXT)
    assert block == f"## Design standards\n\n{knowledge.fenced(DESIGN_DIRECTION, DIRECTION_TEXT)}"


def test_the_preamble_with_a_direction_carries_it_after_the_standards(repo: Path) -> None:
    commit(repo, {"DESIGN_STANDARDS.md": STANDARDS_TEXT})
    ports = memory_ports(knowledge=FilesystemKnowledge(repo))
    design = preamble(UX_LEAD, ports, repo, DIRECTION_TEXT)[1]
    assert design == STANDARDS_BLOCK + "\n\n" + knowledge.fenced(DESIGN_DIRECTION, DIRECTION_TEXT)


def test_the_preamble_without_a_direction_calls_design_exactly_as_it_always_did() -> None:
    class OldKnowledge:
        """A port written before the parameter existed: it takes only `root`."""

        def design(self, root: Path | None = None) -> str:
            return "old"

    old: Any = OldKnowledge()
    assert preamble(UX_LEAD, memory_ports(knowledge=old), Path("/r"))[1] == "old"


# --- GitDesignDirectionReader: the text ------------------------------------------------


def test_the_reader_reads_the_committed_text_and_not_the_working_tree(repo: Path) -> None:
    head = commit(repo, {DESIGN_DIRECTION: DIRECTION_TEXT})
    (repo / DESIGN_DIRECTION).write_text("edited, not committed\n")
    assert GitDesignDirectionReader(repo).read(head) == (DIRECTION_TEXT, ())


def test_an_older_commit_returns_its_own_text(repo: Path) -> None:
    old = commit(repo, {DESIGN_DIRECTION: "old\n"})
    commit(repo, {DESIGN_DIRECTION: "new\n"})
    assert GitDesignDirectionReader(repo).read(old)[0] == "old\n"


def test_an_absent_file_is_none(repo: Path) -> None:
    head = commit(repo, {"README.md": "x"})
    (repo / DESIGN_DIRECTION).parent.mkdir(parents=True)
    (repo / DESIGN_DIRECTION).write_text("untracked\n")
    assert GitDesignDirectionReader(repo).read(head) == (None, ())


def test_a_direction_that_is_a_symlink_is_none(repo: Path) -> None:
    (repo / "docs/product").mkdir(parents=True)
    (repo / DESIGN_DIRECTION).symlink_to("/etc/passwd")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "link")
    assert GitDesignDirectionReader(repo).read(git(repo, "rev-parse", "HEAD"))[0] is None


def test_the_size_limit_is_exact(repo: Path) -> None:
    exact = commit(repo, {DESIGN_DIRECTION: b"a" * 65536})
    over = commit(repo, {DESIGN_DIRECTION: b"a" * 65537})
    assert len(GitDesignDirectionReader(repo).read(exact)[0] or "") == 65536
    assert refusal(repo, over).cause == "too_large"


def test_a_text_that_is_not_utf8_is_an_encoding_refusal(repo: Path) -> None:
    head = commit(repo, {DESIGN_DIRECTION: b"\xff\xfe\xfa"})
    assert refusal(repo, head).cause == "encoding"


def test_a_short_or_unknown_commit_is_a_commit_refusal(repo: Path) -> None:
    head = commit(repo, {DESIGN_DIRECTION: DIRECTION_TEXT})
    assert refusal(repo, head[:12]).cause == "commit"
    assert refusal(repo, "HEAD").cause == "commit"
    assert refusal(repo, head.upper()).cause == "commit"
    assert refusal(repo, "0" * 40).cause == "commit"


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("git", 1), FileNotFoundError("git")])
def test_a_timeout_or_a_missing_git_is_a_git_refusal(
    repo: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    head = commit(repo, {DESIGN_DIRECTION: DIRECTION_TEXT})

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(design_direction_reader.subprocess, "run", broken)
    assert refusal(repo, head).cause == "git"


def test_inherited_git_variables_are_stripped_from_the_environment(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = commit(repo, {DESIGN_DIRECTION: DIRECTION_TEXT})
    monkeypatch.setenv("GIT_DIR", str(repo / "nowhere"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(repo / "no-index"))
    seen: list[dict[str, str]] = []
    real = subprocess.run

    def spying(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["env"])
        return real(*args, **kwargs)

    monkeypatch.setattr(design_direction_reader.subprocess, "run", spying)
    assert GitDesignDirectionReader(repo).read(head)[0] == DIRECTION_TEXT
    assert seen
    for env in seen:
        assert "GIT_DIR" not in env and "GIT_INDEX_FILE" not in env
        assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert _git_env({"GIT_DIR": "x", "HOME": "/h"}).get("HOME") == "/h"


def test_no_refusal_carries_a_path_a_sha_or_git_output(repo: Path) -> None:
    bad_text = commit(repo, {DESIGN_DIRECTION: b"\xff"})
    large = commit(repo, {DESIGN_DIRECTION: b"a" * 70000})
    many = commit_index(repo, moodboard_rows(501))
    caught = [
        refusal(repo, bad_text),
        refusal(repo, large),
        refusal(repo, many),
        refusal(repo, bad_text[:7]),
        refusal(repo, "0" * 40),
    ]
    for error in caught:
        assert error.args == (error.cause,)
        text = f"{error!s} {error!r}"
        for secret in (bad_text, large, many, "docs/product", "design-direction", "fatal"):
            assert secret not in text


# --- GitDesignDirectionReader: the moodboard ---------------------------------------------


def test_an_absent_moodboard_directory_is_an_empty_tuple(repo: Path) -> None:
    head = commit(repo, {DESIGN_DIRECTION: DIRECTION_TEXT, "docs/product/design-system/x.md": "x"})
    assert GitDesignDirectionReader(repo).read(head)[1] == ()


def test_a_file_where_the_moodboard_directory_should_be_is_an_empty_tuple(repo: Path) -> None:
    head = commit(repo, {MOODBOARD: "not a directory"})
    assert GitDesignDirectionReader(repo).read(head) == (None, ())


def test_a_nested_file_is_relative_to_the_moodboard_directory(repo: Path) -> None:
    head = commit(
        repo,
        {f"{MOODBOARD}/a.png": b"\x89PNG", f"{MOODBOARD}/sub/b.png": b"\x89PNG"},
    )
    assert GitDesignDirectionReader(repo).read(head)[1] == ("a.png", "sub/b.png")


def test_an_executable_moodboard_file_counts(repo: Path) -> None:
    (repo / MOODBOARD).mkdir(parents=True)
    (repo / MOODBOARD / "run.png").write_bytes(b"x")
    (repo / MOODBOARD / "run.png").chmod(0o755)
    head = commit(repo, {})
    assert git(repo, "ls-tree", "-r", head, "--", MOODBOARD).startswith("100755")
    assert GitDesignDirectionReader(repo).read(head)[1] == ("run.png",)


def test_symlinks_and_submodules_are_ignored(repo: Path) -> None:
    base = commit(repo, {"README.md": "x"})
    regular = git(repo, "hash-object", "-w", "--stdin", stdin=b"x")
    target = git(repo, "hash-object", "-w", "--stdin", stdin=b"target")
    index = (
        f"100644 {regular}\t{MOODBOARD}/real.png\n"
        f"120000 {target}\t{MOODBOARD}/l.png\n"
        f"160000 {base}\t{MOODBOARD}/module\n"
    )
    git(repo, "update-index", "--add", "--index-info", stdin=index.encode())
    git(repo, "commit", "-q", "-m", "mixed")
    head = git(repo, "rev-parse", "HEAD")
    assert GitDesignDirectionReader(repo).read(head)[1] == ("real.png",)


def test_501_rows_of_which_two_are_symlinks_are_499_entries(repo: Path) -> None:
    head = commit_index(repo, moodboard_rows(499, symlinks=2))
    assert len(GitDesignDirectionReader(repo).read(head)[1]) == 499


def test_500_regular_files_are_allowed_and_501_are_too_many(repo: Path) -> None:
    exact = commit_index(repo, moodboard_rows(500))
    assert len(GitDesignDirectionReader(repo).read(exact)[1]) == 500
    over = commit_index(repo, moodboard_rows(501))
    assert refusal(repo, over).cause == "too_many_entries"


def test_a_file_name_that_is_not_utf8_is_an_encoding_refusal(repo: Path) -> None:
    head = commit_index(repo, [("100644", f"{MOODBOARD}/".encode() + b"\xff\xfe.png")])
    assert refusal(repo, head).cause == "encoding"


def test_a_symlink_with_a_name_that_is_not_utf8_is_ignored_not_refused(repo: Path) -> None:
    head = commit_index(repo, [("120000", f"{MOODBOARD}/".encode() + b"\xff.png")])
    assert GitDesignDirectionReader(repo).read(head)[1] == ()


def test_what_the_reader_returns_makes_the_direction_ready(repo: Path) -> None:
    text = (
        "## Concepto\nCalm.\n\n## Referencias\n- a.png — x\n\n"
        "## Tokens\n- radius 4\n\n## Prohibidos\n- gradients\n"
    )
    head = commit(repo, {DESIGN_DIRECTION: text, f"{MOODBOARD}/a.png": b"\x89PNG"})
    read_text, entries = GitDesignDirectionReader(repo).read(head)
    assert read_text == text
    assert design_direction.state(read_text, entries).state == "ready"
    # With the picture gone from the commit, the same citation is no longer a reference.
    git(repo, "rm", "-q", f"{MOODBOARD}/a.png")
    git(repo, "commit", "-q", "-m", "drop")
    gone = GitDesignDirectionReader(repo).read(git(repo, "rev-parse", "HEAD"))
    assert design_direction.state(gone[0], gone[1]).state == "incomplete"


# --- the 300-line cap, through the real preflight and a git workspace ----------------------


def lines(count: int) -> str:
    return "".join(f"line {i}\n" for i in range(count))


def regressed(repo: Path, base: str, head: str) -> list[str]:
    ports = memory_ports(
        knowledge=FilesystemKnowledge(repo), workspace=GitWorkspace(repo, IDENTITY)
    )
    return preflight.criteria_regressed(ports, base, head)


def test_a_direction_new_at_the_head_over_the_cap_is_refused(repo: Path) -> None:
    base = commit(repo, {"README.md": "x"})
    head = commit(repo, {DESIGN_DIRECTION: lines(301)})
    messages = regressed(repo, base, head)
    assert len(messages) == 1
    assert DESIGN_DIRECTION in messages[0]


def test_a_direction_inherited_over_the_cap_is_not_refused(repo: Path) -> None:
    base = commit(repo, {DESIGN_DIRECTION: lines(301)})
    head = commit(repo, {"README.md": "x"})
    assert regressed(repo, base, head) == []


def test_a_direction_over_the_cap_at_both_and_shorter_at_the_head_is_not_refused(
    repo: Path,
) -> None:
    base = commit(repo, {DESIGN_DIRECTION: lines(320)})
    head = commit(repo, {DESIGN_DIRECTION: lines(305)})
    assert regressed(repo, base, head) == []


def test_a_direction_over_the_cap_at_both_and_longer_at_the_head_is_refused(
    repo: Path,
) -> None:
    base = commit(repo, {DESIGN_DIRECTION: lines(301)})
    head = commit(repo, {DESIGN_DIRECTION: lines(302)})
    assert len(regressed(repo, base, head)) == 1


def test_a_direction_at_the_cap_is_not_refused(repo: Path) -> None:
    base = commit(repo, {"README.md": "x"})
    head = commit(repo, {DESIGN_DIRECTION: lines(300)})
    assert regressed(repo, base, head) == []


# --- _definitions: PM's destilado never writes the direction --------------------------------


@pytest.mark.parametrize("slug", ["design-direction", "design-system/moodboard/notes"])
def test_a_definition_resolving_to_the_direction_or_the_moodboard_is_refused(
    repo: Path, slug: str
) -> None:
    store = FilesystemKnowledge(repo)
    with pytest.raises(ValueError, match="design direction"):
        store.write_definitions({slug: "# x"})
    assert not (repo / DESIGN_DIRECTION).exists()


def test_an_ordinary_definition_is_still_written(repo: Path) -> None:
    written = FilesystemKnowledge(repo).write_definitions({"check-ins": "# Check-ins"})
    assert written == [repo / "docs/product/check-ins.md"]
