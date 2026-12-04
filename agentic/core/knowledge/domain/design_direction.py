"""The design direction of a product: what the owner wrote down about how it should look.

Pure: nothing here reads a file or runs git. The adapters hand it text and the names of the
moodboard files; it answers six questions and each has one decider:

- `state`: is the direction absent, incomplete or ready.
- `reference_key`: what an entry of `## Referencias` points at (the one normaliser).
- `reference_keys`: the keys of the entries of `## Referencias`.
- `cited`: is a line something the owner wrote, or an answer they gave.
- `is_direction_path`: is a path the direction or under the moodboard.
- `with_decisions`: the single writer of `## Decisiones` and the only place that shapes the
  line of an entry (`- <date> · Design <n> (GH-<issue>): <text>`).

Comments (`<!-- ... -->`) are stripped by `_visible`, the only scanner; `state`, `cited` and
`with_decisions` all read through it, so none of them recognises code fences.
"""

from __future__ import annotations

import posixpath
import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from .criteria_lines import CRITERIA_MAX_LINES, line_count

DESIGN_DIRECTION = "docs/product/design-direction.md"
MOODBOARD_DIR = "docs/product/design-system/moodboard/"

# The fixed headings, in file order; the first four must be filled for the direction to be ready.
HEADINGS = (
    "Concepto",
    "Referencias",
    "Tokens",
    "Prohibidos",
    "Componentes",
    "Gráficos",
    "Decisiones",
)
REQUIRED = ("Concepto", "Referencias", "Tokens", "Prohibidos")

DirectionState = Literal["absent", "incomplete", "ready"]

_COMMENT_OPEN = "<!--"
_COMMENT_CLOSE = "-->"
_HEADING_LINES = {f"## {name}": name for name in HEADINGS}
_ENTRY_PREFIX = "- "
_ENTRY_SEPARATOR = " — "
_LIST_MARKER = re.compile(r"^(?:[-*+]|[0-9]+\.)\s+")
_URL_FORM = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://")


@dataclass(frozen=True)
class DirectionReading:
    """The verdict of `state` and the required headings still unfilled, in file order."""

    state: DirectionState
    unfilled: tuple[str, ...]


@dataclass(frozen=True)
class VisibleLine:
    """A line of the text outside its comments, and where it ends in the original text:
    `end` is the offset just after its terminator, None when it has none."""

    text: str
    end: int | None


# A comment (to its close, or to the end of the text), a terminator, a run of ordinary
# characters, or a lone `<`: together they cover the whole text.
_TOKEN = re.compile(r"<!--.*?(-->|\Z)|\r\n|\r|\n|[^<\r\n]+|<", re.DOTALL)
_TERMINATOR = re.compile(r"\r\n|\r|\n")


def _scan(text: str) -> tuple[list[VisibleLine], bool]:
    """The visible lines of the raw `text`, and whether it ends inside an unclosed comment.

    Terminators are `\\r\\n`, `\\r` and `\\n`, read from the raw text with no normalisation. An
    unclosed comment covers to the end of the text; what is outside a comment on the same line
    stays (`a <!-- x --> b` is `a  b`); a comment that spans lines swallows what is inside,
    headings and terminators included. Fenced blocks get no exception."""
    lines: list[VisibleLine] = []
    kept: list[str] = []
    unclosed = False
    for match in _TOKEN.finditer(text):
        token = match.group()
        if token.startswith(_COMMENT_OPEN):
            unclosed = match.group(1) == ""
        elif token in ("\r\n", "\r", "\n"):
            lines.append(VisibleLine("".join(kept), match.end()))
            kept = []
        else:
            kept.append(token)
    lines.append(VisibleLine("".join(kept), None))
    return lines, unclosed


def _visible(text: str) -> list[VisibleLine]:
    """The lines of `text` with every comment removed: the only comment scanner."""
    return _scan(text)[0]


def _visible_lines(text: str) -> list[str]:
    return [line.text for line in _visible(text)]


def state(text: str | None, moodboard_entries: Collection[str]) -> DirectionReading:
    """The only decider of absent, incomplete or ready, with the required headings unfilled.

    `None` (no file) is absent; `""` is incomplete. A heading is a visible line whose
    stripped text is exactly `## <Name>` for one of `HEADINGS`; the first occurrence wins.
    A section is filled when it holds a visible line that is not blank, so a placeholder
    comment counts as empty. `Referencias` is filled only with an entry whose
    `reference_key` is not None. Componentes, Gráficos and Decisiones never block ready.

    The reading is literal: a repeated heading, a `### Tokens` or a `## Otro` line is
    content, and fills the section it falls in."""
    if text is None:
        return DirectionReading("absent", REQUIRED)
    sections = _sections(text)
    unfilled = tuple(name for name in REQUIRED if not _filled(name, sections, moodboard_entries))
    return DirectionReading("incomplete" if unfilled else "ready", unfilled)


@dataclass(frozen=True)
class _Span:
    heading: int
    content: list[int]


def _walk(lines: Sequence[VisibleLine]) -> dict[str, _Span]:
    """The index of the heading and of the non-blank visible lines under each heading, the one
    walk `_sections` and `with_decisions` share: the first occurrence of a heading wins, and
    lines before the first heading belong to no section."""
    spans: dict[str, _Span] = {}
    current: _Span | None = None
    for index, line in enumerate(lines):
        stripped = line.text.strip()
        name = _HEADING_LINES.get(stripped)
        if name is not None and name not in spans:
            current = spans[name] = _Span(index, [])
        elif current is not None and stripped:
            current.content.append(index)
    return spans


def _sections(text: str) -> dict[str, list[str]]:
    """The non-blank visible lines under each heading, the one walk `state` and
    `reference_keys` share."""
    lines = _visible(text)
    return {name: [lines[i].text for i in span.content] for name, span in _walk(lines).items()}


def reference_keys(text: str | None, moodboard_entries: Collection[str]) -> frozenset[str]:
    """The keys of the entries of `## Referencias`: what `reference_key` gives for each of its
    lines, without the lines that are not entries. No file has none."""
    if text is None:
        return frozenset()
    return _keys(_sections(text), moodboard_entries)


def _keys(sections: dict[str, list[str]], moodboard_entries: Collection[str]) -> frozenset[str]:
    keys = (reference_key(line, moodboard_entries) for line in sections.get("Referencias", []))
    return frozenset(key for key in keys if key is not None)


def _filled(name: str, sections: dict[str, list[str]], moodboard_entries: Collection[str]) -> bool:
    if name == "Referencias":
        return bool(_keys(sections, moodboard_entries))
    return bool(sections.get(name))


def reference_key(entry: str, moodboard_entries: Collection[str]) -> str | None:
    """What an entry of `## Referencias` points at, or None: the one normaliser.

    Only a line that starts with `- ` is an entry; its key is the text up to ` — ` (all of it
    when there is none), stripped. A key is either:

    - a URL with an http or https scheme and a host: scheme and host in lower case, userinfo
      and port as written, the fragment and a trailing `/` dropped, the query kept;
    - a moodboard path: relative to `MOODBOARD_DIR`, in POSIX form, with one leading `./`
      dropped, in NFC, case-sensitive, and present in `moodboard_entries` (also relative).

    Anything else -- `..`, absolute, empty, `a//b.png`, not in the entries -- is None. Never
    raises."""
    if not entry.startswith(_ENTRY_PREFIX) or "\n" in entry or "\r" in entry:
        return None
    key = entry[len(_ENTRY_PREFIX) :].split(_ENTRY_SEPARATOR, 1)[0].strip()
    if _URL_FORM.match(key):
        return _url_key(key)
    return _path_key(key, moodboard_entries)


def _url_key(key: str) -> str | None:
    if any(char.isspace() for char in key):
        return None
    try:
        parts = urlsplit(key)
        _ = parts.port  # a non-numeric or out-of-range port raises here
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return None
    userinfo, at, hostport = parts.netloc.rpartition("@")
    netloc = f"{userinfo}{at}{hostport.lower()}"
    return urlunsplit((scheme, netloc, parts.path.removesuffix("/"), parts.query, ""))


def _path_key(key: str, moodboard_entries: Collection[str]) -> str | None:
    path = unicodedata.normalize("NFC", key.removeprefix("./"))
    if not path or any(segment in ("", ".", "..") for segment in path.split("/")):
        return None
    known = {unicodedata.normalize("NFC", known_path) for known_path in moodboard_entries}
    return path if path in known else None


def _unmarked(line: str) -> str:
    """`line` stripped, without one leading list marker (`-`, `*`, `+` or digits and a `.`,
    followed by whitespace) and stripped again."""
    return _LIST_MARKER.sub("", line.strip(), count=1).strip()


def cited(text: str | None, line: str, answer_tokens: Collection[str]) -> bool:
    """True when `line` is something the owner wrote or answered: its stripped text equals the
    stripped text of one of the `Design <n>` tokens in `answer_tokens`, or equals that of a
    non-blank visible line of `text`, both without one leading list marker, so `- Sin sombras`
    and `Sin sombras` are the same line. `None` is no direction text: no line, only tokens.
    Case, punctuation and emphasis stay exact. Compared by text, never by line number; a blank
    line is never cited, and a line inside a comment is not in the text.

    Known limit, kept on purpose: the match is blind to sections. A heading, a line of another
    section than the one the cite means, and the token of a question the owner closed by a rule
    are all cited."""
    wanted = _unmarked(line)
    if not wanted:
        return False
    if line.strip() in {token.strip() for token in answer_tokens}:
        return True
    if text is None:
        return False
    return any(_unmarked(visible) == wanted for visible in _visible_lines(text))


def is_direction_path(path: str) -> bool:
    """True for `DESIGN_DIRECTION` and for anything strictly under `MOODBOARD_DIR`, after
    `posixpath.normpath` and NFC so no spelling of the name gets around it. The only decider
    of that question, and the one every write path under `docs/product/` must ask."""
    resolved = unicodedata.normalize("NFC", posixpath.normpath(path))
    return resolved == DESIGN_DIRECTION or resolved.startswith(MOODBOARD_DIR)


_DECISIONS = "Decisiones"
_DECISIONS_HEADING = f"## {_DECISIONS}"
_ENTRY_MAX_CHARS = 240
_ELLIPSIS = "…"


@dataclass(frozen=True)
class DirectionEntry:
    """One pick of the owner to log: the design question's number, the task's issue, the date
    and what was picked."""

    number: int
    issue: int
    date: str
    text: str


@dataclass(frozen=True)
class DecisionsWritten:
    """The entries are in `text` (every one already there, or just added)."""

    text: str
    outcome: Literal["written"] = field(default="written", init=False)


@dataclass(frozen=True)
class DecisionsHeading:
    """There is no single `## Decisiones` to write under, or the write would not be read back
    inside it. Nothing is written."""

    outcome: Literal["heading"] = field(default="heading", init=False)


@dataclass(frozen=True)
class DecisionsOverCap:
    """The result would be past `CRITERIA_MAX_LINES` and longer than the text. Nothing is
    written; `lines` is what it would have."""

    lines: int
    outcome: Literal["over_cap"] = field(default="over_cap", init=False)


DecisionsResult = DecisionsWritten | DecisionsHeading | DecisionsOverCap


def _flat(text: str) -> str:
    """One line, no control character, runs of whitespace collapsed."""
    one_line = " ".join(text.splitlines())
    spaced = "".join(" " if unicodedata.category(char) == "Cc" else char for char in one_line)
    return " ".join(spaced.split())


def _clean(text: str) -> str:
    """The text of an entry: flat, with no comment token, cut at `_ENTRY_MAX_CHARS` on a word
    boundary and closed with an ellipsis."""
    flat = _flat(text)
    while _COMMENT_OPEN in flat or _COMMENT_CLOSE in flat:
        flat = flat.replace(_COMMENT_OPEN, "< !--").replace(_COMMENT_CLOSE, "-- >")
    if len(flat) <= _ENTRY_MAX_CHARS:
        return flat
    head = flat[: _ENTRY_MAX_CHARS - len(_ELLIPSIS)]
    if flat[len(head)] != " " and " " in head:
        head = head[: head.rindex(" ")]
    return head.rstrip() + _ELLIPSIS


def _token(entry: DirectionEntry) -> str:
    return f"Design {entry.number} (GH-{entry.issue})"


def _entry_line(entry: DirectionEntry) -> str:
    return f"- {_clean(entry.date)} · {_token(entry)}: {_clean(entry.text)}"


def with_decisions(text: str | None, entries: Sequence[DirectionEntry]) -> DecisionsResult:
    """The only writer of `## Decisiones` and the only place that shapes an entry's line.

    Each entry becomes `- <date> · Design <n> (GH-<issue>): <text>` after the last non-blank
    visible line of the section (after the heading when it is empty), with the line ending of
    the line before it. An entry whose token `Design <n> (GH-<issue>)` is already on a visible
    line of the section, or repeated in `entries`, is skipped; when none is left the very same
    `text` comes back. Every other byte of `text` is kept.

    `heading` when there is no text, or not exactly one visible line `## Decisiones`, or the
    insertion point is hidden by an unclosed comment, or the result does not read back with
    every token on a visible line of the section. `over_cap` when the result is past
    `CRITERIA_MAX_LINES` and longer than `text`. Both write nothing."""
    if text is None:
        return DecisionsHeading()
    lines, unclosed = _scan(text)
    if sum(1 for line in lines if line.text.strip() == _DECISIONS_HEADING) != 1:
        return DecisionsHeading()
    span = _walk(lines)[_DECISIONS]
    present = [lines[index].text for index in span.content]
    fresh: dict[str, str] = {}
    for entry in entries:
        token = _token(entry)
        if token not in fresh and not any(token in line for line in present):
            fresh[token] = _entry_line(entry)
    if not fresh:
        return DecisionsWritten(text)
    anchor = lines[span.content[-1] if span.content else span.heading]
    if anchor.end is None:
        if unclosed:
            return DecisionsHeading()
        found = _TERMINATOR.search(text)
        terminator = found.group() if found else "\n"
        head, tail = text + terminator, ""
    else:
        terminator = "\r\n" if text[anchor.end - 2 : anchor.end] == "\r\n" else text[anchor.end - 1]
        head, tail = text[: anchor.end], text[anchor.end :]
    written = head + "".join(line + terminator for line in fresh.values()) + tail
    section = _sections(written).get(_DECISIONS, [])
    if not all(any(token in line for line in section) for token in fresh):
        return DecisionsHeading()
    count = line_count(written)
    if count > CRITERIA_MAX_LINES and count > line_count(text):
        return DecisionsOverCap(count)
    return DecisionsWritten(written)
