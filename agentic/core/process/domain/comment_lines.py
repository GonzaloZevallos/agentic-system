"""The one reader of the plain lines of an owner's comment or an interview, pure.

`plain_lines` is the only owner of the fence and quote rule: `drawing` and `design_answer` read
lines through it and keep no fence, quote or blank-line logic of their own."""

from __future__ import annotations

import re
from collections.abc import Iterator

_FENCE = re.compile(r"^\s*(```|~~~)")


def plain_lines(text: str) -> Iterator[str]:
    """The lines of `text`, raw and unstripped (split with `splitlines()`), that are not blank
    and sit outside a fenced block and a quote (first non-blank character `>`), in order.
    A fence opens and closes on a line starting with ``` or ~~~, and closes only on the same
    marker; an unclosed fence swallows the rest of the text. A fence line is never yielded."""
    fence: str | None = None
    for line in text.splitlines():
        marker = _FENCE.match(line)
        if marker:
            fence = None if fence == marker.group(1) else (fence or marker.group(1))
            continue
        if fence is not None or line.lstrip().startswith(">") or not line.strip():
            continue
        yield line
