"""The optional `design` block of the product stack (ADR-0040, glossary: Diseño del
producto): where the static prototype lives, and the two commands -- `sample_app` and
`compare` -- a design role may run instead of a browser or an arbitrary URL.

Declared under `design` in `.agentic/stack.yaml` (`core.knowledge.domain.stack`) and
validated there, at load -- a broken declaration never reaches this module, which is
pure: no filesystem, no YAML, nothing of a stack the domain does not already hand it
as a `Design`. Read at the task's base, like `checks` and `witness`, never at the
branch's HEAD: a task that edits the block does not change the bar it is measured
against (`core.knowledge.domain.stack`'s own docstring)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Capture:
    """One approved capture of a screen (glossary: Dibujo aprobado): `image` is its path
    inside the repo, normalised, `screen` the name of the screen it draws, and `paths`
    the `fnmatch` globs, relative to the repo root, of the code that implements it --
    `()` when the product did not say."""

    image: str
    screen: str
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class VisualSize:
    """One size the screens are looked at: a slug and its width and height, both above 0."""

    name: str
    width: int
    height: int


@dataclass(frozen=True)
class VisualScreen:
    """One screen of the visual declaration: its slug, the globs of the files that draw it,
    relative to the repo root, and the slugs of its states."""

    screen: str
    paths: tuple[str, ...]
    states: tuple[str, ...]


@dataclass(frozen=True)
class Visual:
    """The optional `design.visual` block (GH-1527): how the product's screens are looked at.
    `paths` are the globs of the UI files and `harness` those of what takes the pictures, both
    matched by `master_gain.matches`; `capture` is the command that takes them; `criteria`,
    `examples` and `calibration` are files of the repo, normalised. `visual.due` reads it and
    nothing calls `due` yet."""

    paths: tuple[str, ...]
    sizes: tuple[VisualSize, ...]
    themes: tuple[str, ...]
    capture: str
    criteria: str
    examples: str
    screens: tuple[VisualScreen, ...]
    harness: tuple[str, ...]
    calibration: str | None = None


@dataclass(frozen=True)
class Design:
    """The product's design block, once `core.knowledge.domain.stack.design` has
    validated it. `prototype` is the directory of static screens, `entry` the screen
    inside it a walk starts from. `sample_app` and `compare` are optional commands:
    `None` is the product declaring neither, not a half-written file -- that failure
    already happened at load, in `core.knowledge`. `captures` are the approved
    captures, `()` when the block declares none. `files` is the listing of the prototype at
    the task's base: the repo-relative paths of every file under `prototype`, sorted, read by
    the application (`ProductStack.prototype_files`) and handed in as data -- this module never
    reads a filesystem. `()` means not listed, never an empty prototype. `visual` is the
    declaration of how the screens are looked at, `None` when the block has none."""

    prototype: str
    entry: str
    sample_app: str | None
    compare: str | None
    captures: tuple[Capture, ...] = ()
    files: tuple[str, ...] = ()
    visual: Visual | None = None


PROTOTYPE_FILES_MAX = 2000
"""The most files of a prototype the system lists: a bigger one is `over_cap`, not truncated."""


@dataclass(frozen=True)
class PrototypeListing:
    """What reading the prototype's files gave: `files` the sorted repo-relative paths when
    `cause` is `listed`, `()` otherwise. The other causes are closed: `whole_repo` (the
    prototype is the repo itself, never listed), `over_cap` (more than `PROTOTYPE_FILES_MAX`
    files) and `unreadable` (git could not say). Never git's own text."""

    files: tuple[str, ...]
    cause: Literal["listed", "whole_repo", "over_cap", "unreadable"]


# The one line the system writes in a lead's section when it cannot back a claim with
# a rendered screen or a comparison -- a fact about the product's own declaration, not
# a role failing (ADR-0040's own "Known risks"). Variants exist for the two narrower
# cases: a block that only lacks one command, so the note names the piece that is
# missing instead of claiming the whole block is gone.
NO_DESIGN_NOTE = "no design block: walk on text, no rendered screens, no comparisons"
NO_SAMPLE_APP_NOTE = "no `sample_app` command: no sample app to walk, text only"
NO_COMPARE_NOTE = "no `compare` command: no comparisons"

# How long PM's early final validation (ADR-0040) waits for `sample_app` to print its
# first non-empty lines before giving up on it: a domain constant, read by the use case
# and the shell adapter alike, never a config a product can tune away the wait on.
SAMPLE_APP_READY_S = 20.0


@dataclass(frozen=True)
class NotReady:
    """The sample app was still running and had printed nothing when `SAMPLE_APP_READY_S` ran
    out (GH-451): the wait lapsed, which is not the command failing. `load` is the machine's
    one-minute load average then, None where it has none. A command that exited, or printed
    its refusal, is a `str` of its own and never this."""

    command: str
    waited_s: float
    load: float | None

    def said(self) -> str:
        load = "unknown" if self.load is None else f"{self.load:.1f}"
        return (
            f"`{self.command}` was not ready after {self.waited_s:g} s (machine load {load}): "
            "the wait ran out, the command did not fail, so this says nothing of the code"
        )


def design_rules(design: Design | None) -> tuple[str, ...]:
    """A permission rule for the lead that may run `compare`, mirroring
    `roles.check_rules`: one `Bash` prefix per declared command, so the lead's own
    reach is exactly the product's own command, nothing wider (ADR-0040, §8).

    `()` for no block, and for a block that declares no `compare` -- the lead walks on
    text either way, and gets no rule to run anything at all."""
    if design is None or design.compare is None:
        return ()
    return (f"Bash({design.compare}:*)",)


def design_facts(design: Design | None) -> str:
    """The prototype's own facts, as a design node's turn message hands them to any
    design role (ADR-0040, §6): the directory and the entry screen, as data, never a
    tool, a framework or a path named in a prompt. `""` for no block at all: the
    caller decides what that absence means for its own section (a thinker's prompt
    already says so in its own words; a lead's gets `NO_DESIGN_NOTE` instead)."""
    if design is None:
        return ""
    return (
        "Design data for this task:\n\n"
        f"- Prototype: `{design.prototype}`\n"
        f"- Entry screen: `{design.entry}`"
    )


def compare_facts(design: Design | None) -> str:
    """The `compare` command, as data, for the lead that may run it -- appended after
    `design_facts`, never in its place. `NO_COMPARE_NOTE` when the block exists but
    declares no `compare`; `""` when there is no block at all, since `design_facts`
    already says so alone and this would only repeat it."""
    if design is None:
        return ""
    if design.compare is None:
        return f"- {NO_COMPARE_NOTE}"
    return f"- Comparisons: run `{design.compare}` and read what it writes, one per screen."
