"""The default fake ports let a UI task reach the design direction reader and judge (GH-1376)."""

from __future__ import annotations

from tests.fakes import memory_ports


def test_default_fake_ports_read_and_judge_the_upstream_tip_as_ready():
    ports = memory_ports()
    upstream = ports.workspace.upstream()
    assert upstream.note is None
    assert upstream.sha is not None
    assert len(upstream.sha) == 40
    assert ports.design_direction_reader is not None
    assert ports.design_direction_judge is not None
    text, moodboard = ports.design_direction_reader.read(upstream.sha)
    assert ports.design_direction_judge.judge(text, moodboard).state == "ready"
