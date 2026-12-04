"""The design direction of a product: what the owner wrote down about how it should look.

Pure: nothing here reads a file or runs git. The adapters hand it text and the names of the
moodboard files; it answers five questions and each has one decider:

- `state`: is the direction absent, incomplete or ready.
- `reference_key`: what an entry of `## Referencias` points at (the one normaliser).
- `reference_keys`: the keys of the entries of `## Referencias`.
- `cited`: is a line something the owner wrote, or an answer they gave.
- `is_direction_path`: is a path the direction or under the moodboard.

Comments (`<!-- ... -->`) are stripped by `_visible_lines`, the only scanner; `state` and
`cited` both read through it.
"""

from __future__ import annotations

import posixpath
import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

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


def _visible_lines(text: str) -> list[str]:
    """The lines of `text` with every comment removed: the only comment scanner.

    Line endings are normalised first. An unclosed comment covers to the end of the text;
    what is outside a comment on the same line stays (`a <!-- x --> b` is `a  b`); a comment
    that spans lines swallows what is inside, headings included. Fenced blocks get no
    exception."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    kept: list[str] = []
    position = 0
    while (start := text.find(_COMMENT_OPEN, position)) != -1:
        kept.append(text[position:start])
        end = text.find(_COMMENT_CLOSE, start + len(_COMMENT_OPEN))
        if end == -1:
            position = len(text)
            break
        position = end + len(_COMMENT_CLOSE)
    kept.append(text[position:])
    return "".join(kept).split("\n")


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


def _sections(text: str) -> dict[str, list[str]]:
    """The non-blank visible lines under each heading, the one walk `state` and
    `reference_keys` share: the first occurrence of a heading wins, and lines before the
    first heading belong to no section."""
    content: dict[str, list[str]] = {}
    current: str | None = None
    for line in _visible_lines(text):
        name = _HEADING_LINES.get(line.strip())
        if name is not None and name not in content:
            content[name] = []
            current = name
        elif current is not None and line.strip():
            content[current].append(line)
    return content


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
