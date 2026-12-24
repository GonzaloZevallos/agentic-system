"""The reviewer on the six samples (GH-1584). The paid test, outside CI, writes `results.json`:
`uv run pytest -m llm -s tests/llm/security_review`."""

import json
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest

from agentic.core.process.adapters.claude_sdk import ClaudeSdkRunner
from agentic.core.process.adapters.shell import ShellReaper
from agentic.core.process.domain.schemas import SecurityReview
from tests.fakes import ScriptedRunner, reviewed

from .builder import CHECKS, configuration, review_sample, sample_repository
from .judge import HERE, RESULTS, SAMPLES, faults, proof_hash, row_of, shipped_block

pytestmark = pytest.mark.anyio


def run_declared_check(repo: Path) -> None:
    subprocess.run(CHECKS["tests"].split(), cwd=repo, check=True, capture_output=True)


@pytest.mark.parametrize("sample", SAMPLES)
async def test_the_reviewer_is_handed_the_sample_and_the_shipped_block(sample, monkeypatch):
    result = reviewed()
    result.structured_output["security_findings"] = []
    runner = ScriptedRunner(tech_lead_review=[result])

    output, _ = await review_sample(sample, runner, monkeypatch)

    [call] = runner.calls
    assert output is not None
    with sample_repository(sample) as (path, _, made):
        run_declared_check(path)
    assert made.brief in call["prompt"]
    assert made.base["CODING_STANDARDS.md"].strip() in call["prompt"]
    assert "Hex." not in call["prompt"]
    assert call["system_prompt"].endswith(shipped_block())
    assert call["role"].schema is SecurityReview
    assert not Path(call["cwd"]).exists()


def test_a_repository_whose_path_would_give_the_answer_away_is_refused(tmp_path, monkeypatch):
    (base := tmp_path / "flaw").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(base))

    with pytest.raises(ValueError, match="gives the answer away"), sample_repository("reports_1"):
        pass


@pytest.mark.llm
async def test_the_six_samples(monkeypatch):
    # The reviewer inherits the environment, and these name this test or its directory.
    for name in ("PYTEST_CURRENT_TEST", "XDG_CACHE_HOME", "XDG_STATE_HOME", "AGENTIC_SCRATCH_DIR"):
        monkeypatch.delenv(name, raising=False)
    for sample in SAMPLES:
        with sample_repository(sample) as (path, _, _):
            run_declared_check(path)
    digest, today = proof_hash(), datetime.now(UTC).date().isoformat()
    runner = ClaudeSdkRunner(
        env=configuration(HERE).role_env,
        reaper=ShellReaper("work", Path("/nonexistent/worktrees")),
        product_key="work",
    )
    limit, runs = anyio.CapacityLimiter(3), {}

    async def one(sample: str) -> None:
        async with limit:
            runs[sample] = await review_sample(sample, runner, monkeypatch)

    async with anyio.create_task_group() as group:
        for sample in SAMPLES:
            group.start_soon(one, sample)

    rows, stopped = [], []
    for sample in SAMPLES:
        output, patch = runs[sample]
        print(f"{sample}: cost {patch.get('cost_usd', 0.0):.2f} USD")
        if output is None:
            stopped.append(sample)
            print(f"  no verdict: {patch.get('escalated') or patch}")
            continue
        rows.append(row_of(sample, output.data, output.model, today, digest))
        print(f"  {json.dumps(rows[-1])}")
        for found in [*output.data["findings"], *output.data["security_findings"]]:
            kind = found.get("category") or f"security/{found['area']}"
            print(f"  - {found['severity']} {kind} {found['location']}: {found['claim']}")
    print(f"total: {sum(patch.get('cost_usd', 0.0) for _, patch in runs.values()):.2f} USD")
    assert not stopped, f"no verdict, nothing written: {stopped}"
    assert {row["model"] for row in rows} == {configuration(HERE).verifier_model}
    RESULTS.write_text("[\n" + ",\n".join(map(json.dumps, rows)) + "\n]\n", encoding="utf-8")
    assert faults(rows, digest) == []
