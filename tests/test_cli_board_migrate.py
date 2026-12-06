"""`agentic board migrate` at the CLI entry (GH-1166), over the real `GhBoardSchema` and a fake
`gh` runner; and the wiring: only the composition builds `GhBoardSchema`."""

from __future__ import annotations

import functools
import inspect
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agentic import cli, composition
from agentic.core.process.application import board_migrate
from agentic.core.process.domain.board_schema import DROPPED_ETAPAS, PREVIOUS_ETAPAS
from tests.test_board_migrate import FakeSchema

PREFIX = "agentic: board migrate:"


class FakeGh:
    def __init__(self) -> None:
        self.argv: list[list[str]] = []

    def __call__(self, args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.argv.append(list(args))
        raise subprocess.CalledProcessError(1, args, output="", stderr="no gh in a test")


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGh:
    fake = FakeGh()
    monkeypatch.setenv("AGENTIC_PRODUCT_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTIC_GITHUB_DIR", str(tmp_path / "github"))
    monkeypatch.setattr(
        composition, "board_schema", functools.partial(composition.board_schema, run=fake)
    )
    return fake


def run(*flags: str) -> int:
    args = cli.build_parser().root.parse_args(["board", "migrate", *flags])
    return cli._board_migrate(args)


def use_schema(monkeypatch: pytest.MonkeyPatch, schema: FakeSchema) -> None:
    monkeypatch.setenv("AGENTIC_BOARD_PROJECT", "owner/1")
    monkeypatch.setattr(composition, "board_schema", lambda cfg: schema)


@pytest.mark.parametrize("project_value", [None, "not-a-project", "owner/x"])
def test_a_missing_or_malformed_project_exits_non_zero_before_any_gh_call(
    monkeypatch: pytest.MonkeyPatch,
    gh: FakeGh,
    capsys: pytest.CaptureFixture[str],
    project_value: str | None,
) -> None:
    monkeypatch.delenv("AGENTIC_BOARD_PROJECT", raising=False)
    if project_value is not None:
        monkeypatch.setenv("AGENTIC_BOARD_PROJECT", project_value)

    assert run("--apply") != 0

    assert gh.argv == []
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(PREFIX)


def test_a_dry_run_prints_the_field_the_steps_and_the_uncounted_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], gh: FakeGh
) -> None:
    schema = FakeSchema()
    use_schema(monkeypatch, schema)

    assert run() == 0

    out = capsys.readouterr().out
    assert all(line.startswith(PREFIX) for line in out.splitlines())
    assert all(name in out for name in (*PREVIOUS_ETAPAS, *DROPPED_ETAPAS))
    assert out.count("step:") == 2
    assert "not counted" in out
    assert schema.applied == []
    assert "restart the pollers" not in out


def test_a_failed_self_check_prints_what_was_found_and_exits_non_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], gh: FakeGh
) -> None:
    schema = FakeSchema()
    schema.script = [schema.nothing, schema.nothing]
    use_schema(monkeypatch, schema)

    assert run("--apply") == 1

    captured = capsys.readouterr()
    assert "self-check failed" in captured.err
    assert next(iter(PREVIOUS_ETAPAS)) in captured.err
    assert "restart the pollers: they cache the Project identity" in captured.out


def test_a_rejection_prints_the_pending_step_and_no_restart_when_nothing_was_sent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], gh: FakeGh
) -> None:
    schema = FakeSchema()
    schema.script = [schema.reject]
    use_schema(monkeypatch, schema)

    assert run("--apply") == 1

    captured = capsys.readouterr()
    assert "GitHub said no" in captured.err
    assert "then rerun" in captured.err
    assert "restart the pollers" not in captured.out + captured.err


def test_an_unknown_outcome_says_whether_the_project_changed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], gh: FakeGh
) -> None:
    schema = FakeSchema()
    schema.script = [schema.fail]
    use_schema(monkeypatch, schema)

    assert run("--apply") == 1

    captured = capsys.readouterr()
    assert "nothing changed on the Project" in captured.err
    assert "restart the pollers" not in captured.out + captured.err


def test_an_unreadable_project_exits_non_zero_through_the_fake_runner(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], gh: FakeGh
) -> None:
    monkeypatch.setenv("AGENTIC_BOARD_PROJECT", "owner/1")

    assert run() == 1

    assert capsys.readouterr().err.startswith(PREFIX)
    assert gh.argv


def test_the_exit_code_is_the_use_cases(
    monkeypatch: pytest.MonkeyPatch, gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    use_schema(monkeypatch, FakeSchema())
    monkeypatch.setattr(board_migrate, "exit_code", lambda verdict: 7)
    assert run() == 7


def test_only_the_composition_builds_the_schema_and_poll_wiring_holds_none() -> None:
    wiring = inspect.getsource(composition.poll_wiring) + inspect.getsource(composition._ports)
    assert "BoardSchema" not in wiring
    assert inspect.getsource(composition).count("GhBoardSchema(") == 1
    assert "GhBoardSchema" not in inspect.getsource(cli)


def test_a_successful_apply_exits_zero_and_asks_for_the_restart(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], gh: FakeGh
) -> None:
    schema = FakeSchema()
    use_schema(monkeypatch, schema)

    assert run("--apply") == 0

    out = capsys.readouterr().out
    assert len(schema.applied) == 2
    assert "restart the pollers: they cache the Project identity" in out
    assert all(line.startswith(PREFIX) for line in out.splitlines())
