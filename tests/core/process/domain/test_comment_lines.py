"""The shared line reader of owner comments: fences, quotes and blanks, pure.

The first block characterizes the behaviour `drawing` had before the rule was extracted, through
`drawing.verdicts`; the second reads `plain_lines` directly."""

from __future__ import annotations

import pytest

from agentic.core.process.domain import drawing
from agentic.core.process.domain.comment_lines import plain_lines


def _verdict(n: int) -> str:
    return f"Drawing {n}: accept"


FENCE_CASES = [
    pytest.param(f"```\n{_verdict(1)}\n", {}, id="unclosed fence swallows the rest"),
    pytest.param(f"~~~\n{_verdict(1)}\n", {}, id="unclosed tilde fence swallows the rest"),
    pytest.param(
        f"```\n~~~\n{_verdict(1)}\n```\n{_verdict(2)}",
        {2: "accept"},
        id="a tilde line inside a backtick fence does not close it",
    ),
    pytest.param(
        f"~~~\n```\n{_verdict(1)}\n~~~\n{_verdict(2)}",
        {2: "accept"},
        id="a backtick line inside a tilde fence does not close it",
    ),
    pytest.param(
        f"```\n{_verdict(1)}\n~~~\n{_verdict(2)}",
        {},
        id="a closing marker that differs leaves the fence open",
    ),
    pytest.param(
        f"   ```\n{_verdict(1)}\n   ```\n{_verdict(2)}",
        {2: "accept"},
        id="an indented fence still fences",
    ),
    pytest.param(f"> {_verdict(1)}\n{_verdict(2)}", {2: "accept"}, id="quote"),
    pytest.param(f"   > {_verdict(1)}\n{_verdict(2)}", {2: "accept"}, id="quote with spaces"),
    pytest.param(f"\n   \n\t\n{_verdict(1)}\n\n", {1: "accept"}, id="blank lines are skipped"),
    pytest.param(f"x\x0b{_verdict(1)}", {1: "accept"}, id="splits on vertical tab"),
    pytest.param(f"x\x0c{_verdict(1)}", {1: "accept"}, id="splits on form feed"),
    pytest.param(f"x {_verdict(1)}", {1: "accept"}, id="splits on line separator"),
    pytest.param(f"x\r\n{_verdict(1)}\r\n", {1: "accept"}, id="CRLF"),
    pytest.param(f"   {_verdict(1)}", {1: "accept"}, id="leading whitespace accepted"),
]


@pytest.mark.parametrize(("text", "given"), FENCE_CASES)
def test_drawing_reads_lines_as_before(text: str, given: dict[int, str]) -> None:
    assert dict(drawing.verdicts(text).given) == given


PLAIN_CASES = [
    pytest.param("", [], id="empty"),
    pytest.param("a\nb", ["a", "b"], id="plain lines"),
    pytest.param("  a  \n\tb", ["  a  ", "\tb"], id="raw, unstripped"),
    pytest.param("a\n\n  \n\t\nb", ["a", "b"], id="blank and whitespace-only skipped"),
    pytest.param("a\n```\nb\n", ["a"], id="unclosed fence swallows the rest"),
    pytest.param("```\n~~~\nb\n```\nc", ["c"], id="tilde inside backtick fence"),
    pytest.param("```\nb\n~~~\nc", [], id="differing marker stays open"),
    pytest.param("  ```\nb\n  ```\nc", ["c"], id="indented fence"),
    pytest.param("> q\n   > q\na", ["a"], id="quotes"),
    pytest.param("a\x0bb\x0cc d", ["a", "b", "c", "d"], id="splitlines separators"),
    pytest.param("a\r\nb\r\n", ["a", "b"], id="CRLF"),
]


@pytest.mark.parametrize(("text", "lines"), PLAIN_CASES)
def test_plain_lines(text: str, lines: list[str]) -> None:
    assert list(plain_lines(text)) == lines
