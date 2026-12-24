"""The real reviewer on the six samples (GH-1584). The free test checks what the model is
handed; the paid one, outside CI, writes `results.json`:
`uv run pytest -m llm -s tests/llm/security_review`."""

import tempfile
from pathlib import Path

import pytest

from agentic.core.process.domain.schemas import SecurityReview
from tests.fakes import ScriptedRunner, reviewed

from .builder import review_sample, sample_repository
from .judge import SAMPLES, shipped_block

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("sample", SAMPLES)
async def test_the_reviewer_is_handed_the_sample_and_the_shipped_block(sample, monkeypatch):
    result = reviewed()
    result.structured_output["security_findings"] = []
    runner = ScriptedRunner(tech_lead_review=[result])

    output, _ = await review_sample(sample, runner, monkeypatch)

    [call] = runner.calls
    assert output is not None
    with sample_repository(sample) as repo:
        brief, standards = repo.sample.brief, repo.sample.base["CODING_STANDARDS.md"]
    assert brief in call["prompt"] and standards.strip() in call["prompt"]
    assert "Hex." not in call["prompt"]
    assert call["system_prompt"].endswith(shipped_block())
    assert call["role"].schema is SecurityReview
    assert not Path(call["cwd"]).exists()


def test_a_repository_whose_path_would_give_the_answer_away_is_refused(tmp_path, monkeypatch):
    (base := tmp_path / "flaw").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(base))

    with pytest.raises(ValueError, match="gives the answer away"), sample_repository("reports_1"):
        pass
