"""A role's playbook: the lessons its reviewed mistakes taught, as data (ADR-0043).

Pure: no I/O, and nothing imported outside the process domain. A playbook is a value
object. The curator (`apply`) is the only thing that changes one, and it only ever adds,
merges, bumps or retires one item at a time, never rewrites the whole: no code path takes
model text and writes a playbook from it. Every add must cite a closed task with a
`Backing` (a return, a finding, a design remark or a human decision, built by code from
the closed document) of this lesson's category for this very role, so a lesson always
traces to a recorded fact.

`ACCOUNTABLE` is the one table that says which role a recorded fact is attributable to;
`accountable`, `attribute` and `PLAYBOOK_ROLES` all read it, so lists cannot drift apart.

`keep` decides whether a rated lesson enters the playbook or waits in `candidates.yaml`;
`archive_due` decides whether one that stopped applying leaves the prompt for
`archived.yaml`. Both read named thresholds and nothing else repeats their comparisons.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Final, Literal, get_args

import yaml

from .copy import copy_location_parts
from .returns import is_return
from .schemas import TaskType
from .task import INTEGRATION, UNOFFERED_CATEGORIES, CopyCategory, FindingCategory

# At most this many items per role, and at most this many characters in one lesson: the
# section rides in the role's system prompt, so both are hard.
PLAYBOOK_MAX_ITEMS = 15
PLAYBOOK_MAX_CHARS = 6000
LESSON_MAX_CHARS = 240
# A lesson is in grace until its role ran this many closed tasks since it reached a prompt:
# `in_grace` is the only comparison, and a lesson in grace is never demoted.
GRACE_TASKS = 5

CATEGORIES: tuple[str, ...] = tuple(
    category for category in get_args(FindingCategory) if category not in UNOFFERED_CATEGORIES
)
# What a lesson can be about: a finding category, or what a finding category cannot say
# (ADR-0056). `design` is a lead's remark, `human-decision` what a person decided on an
# escalation, `definition` a return of the PRD. No `FindingCategory` is added: this is a
# superset of it, and `ChangeCategory` already pairs `definition` with it the same way.
LessonCategory = FindingCategory | CopyCategory | Literal["design", "human-decision", "definition"]
COPY_CATEGORIES: tuple[str, ...] = get_args(CopyCategory)
LESSON_CATEGORIES: tuple[str, ...] = (
    *CATEGORIES,
    *COPY_CATEGORIES,
    "design",
    "human-decision",
    "definition",
)
# The pair a review writes into `return_history` (`roles.pair_for`, a test pins the two
# together): the returns the table attributes to a Developer or to Tech Lead come from it.
REVIEW_PAIR = "Tech Lead→Developer"
# The other pairs whose returns the table attributes (a test pins each to `roles`).
DEFINITION_PAIR = "PM→Product Analyst"
DESIGN_PAIRS = {"UX Lead→UX Designer": "ux", "UI Lead→UI Designer": "ui"}
# The categories that are the plan's, not the branch's: Tech Lead's own mistake.
_PLANNER = ("plan-calibration", "integration-crosscut")
SECTION_TITLE = "### Playbook"
# The other files `.agentic/playbooks/` holds at its top level: the delivery's own
# records, not a role's playbook. `summaries/` is a subdirectory and never listed.
RECORD_FILES = ("reflected", "rejected", "candidates", "archived")

# Where a fact comes from: a return in `return_history`, a finding row, a design remark,
# or a human decision in the HUMAN section.
Source = Literal["return", "finding", "design", "human_decision"]
# What the fact is, for attribution: a Tech Lead review (`review`), PM's early final
# validation (`final_validation`, to the Developer of the subtask), PM's return of the
# PRD (`definition`), a lead's remark (`design`) or a finding of Tech Writer's review of the
# texts (`copy_review`).
Origin = Literal["review", "final_validation", "definition", "design", "copy_review"]
INTEGRATION_QUALIFIER = "integration"


def _owner(origin: str, task_type: str, category: str, qualifier: str) -> str:
    if origin == "definition":
        return "product_analyst"
    if origin == "design":
        return "ux_designer" if qualifier == "ux" else "ui_designer"
    if origin == "copy_review" and category == "copy-criteria-written":
        return "tech_writer"
    developer = "developer_integrator" if qualifier == INTEGRATION_QUALIFIER else "developer"
    if origin == "review" and category in _PLANNER:
        return "tech_lead_platform" if task_type == "platform_enhancement" else "tech_lead"
    return developer


def _rows() -> dict[tuple[str, str, str, str], str]:
    rows: dict[tuple[str, str, str, str], str] = {}
    for task_type in get_args(TaskType):
        for origin, categories, qualifiers in (
            ("review", CATEGORIES, ("", INTEGRATION_QUALIFIER)),
            ("final_validation", CATEGORIES, ("", INTEGRATION_QUALIFIER)),
            ("definition", ("definition",), ("",)),
            ("design", ("design",), ("ux", "ui")),
            ("copy_review", COPY_CATEGORIES, ("", INTEGRATION_QUALIFIER)),
        ):
            for category in categories:
                for qualifier in qualifiers:
                    key = (origin, task_type, category, qualifier)
                    rows[key] = _owner(origin, task_type, category, qualifier)
    return rows


# (origin, task type, category, qualifier) -> the slug a fact is attributable to. The
# qualifier is `integration` for the integrator's subtask, `ux`/`ui` for a lead's side.
ACCOUNTABLE: dict[tuple[str, str, str, str], str] = _rows()
PLAYBOOK_ROLES = frozenset(ACCOUNTABLE.values())


def finding_origin(location: str) -> Origin:
    """The origin of a findings row that is not PM's final validation, by its `location`: a
    text finding of Tech Writer's review, or a Tech Lead review's."""
    return "copy_review" if copy_location_parts(location) is not None else "review"


def attribute(origin: Origin, task_type: str, category: str, qualifier: str = "") -> str | None:
    """The slug a fact of `origin` and `category` is attributable to, or `None`."""
    return ACCOUNTABLE.get((origin, task_type, category, qualifier))


@dataclass(frozen=True)
class Backing:
    """One recorded fact a lesson can cite, built by code from a closed document, never
    from prose: `slug` is the role it is attributable to, `category` the lesson category
    it backs, `ref` the decision number for a `human_decision` (else empty)."""

    source: Source
    slug: str
    category: str
    ref: str = ""


def return_backing(entry: Mapping[str, Any], task_type: str) -> Backing | None:
    """The `Backing` a `return_history` entry makes, or `None`: a landing return, a pair
    the table does not name (PM's return to Tech Lead has no subtask to attribute to)."""
    if not is_return(entry):
        return None  # the landing reopened the stage; no role returned it
    pair = entry.get("pair")
    category = entry.get("category")
    if not isinstance(pair, str) or not isinstance(category, str):
        return None
    base, _, subtask = pair.partition(":")
    origin: Origin
    if base == REVIEW_PAIR:
        qualifier = INTEGRATION_QUALIFIER if subtask == INTEGRATION else ""
        origin, kind = "review", category
    elif base == DEFINITION_PAIR:
        origin, kind, qualifier = "definition", "definition", ""
    elif base in DESIGN_PAIRS:
        origin, kind, qualifier = "design", "design", DESIGN_PAIRS[base]
    else:
        return None
    slug = attribute(origin, task_type, kind, qualifier)
    return Backing("return", slug, kind) if slug else None


def accountable(entry: Mapping[str, Any], task_type: str) -> str | None:
    """The slug of the role a Tech Lead review return (`REVIEW_PAIR`) is attributable to,
    or `None`: a landing return, any other pair, a task type the table does not name.
    The other pairs' returns are `return_backing`'s."""
    backing = return_backing(entry, task_type)
    if backing is None or not str(entry.get("pair", "")).startswith(REVIEW_PAIR):
        return None
    return backing.slug


# ---- text ----------------------------------------------------------------------------

_FORBIDDEN = (
    ("\n", "a newline"),
    ("\r", "a newline"),
    ("`", "a backtick"),
    ("{{", "a `{{` placeholder"),
    ("http://", "a url"),
    ("https://", "a url"),
)


def lesson_refusal(text: str) -> str | None:
    """Why `text` cannot be a lesson, or `None`: one line, at most `LESSON_MAX_CHARS`,
    with nothing that would be read as markup, a placeholder or a link in a prompt."""
    if not text.strip():
        return "the lesson is empty"
    if len(text.strip()) > LESSON_MAX_CHARS:
        return f"the lesson is longer than {LESSON_MAX_CHARS} characters"
    for needle, name in _FORBIDDEN:
        if needle in text:
            return f"the lesson contains {name}"
    return None


def normalise(text: str) -> str:
    """The form two lessons are compared in: lowercase, whitespace collapsed."""
    return " ".join(text.lower().split())


# ---- the playbook --------------------------------------------------------------------

# What keeps a lesson (ADR-0056): `keep` is the only place these are compared.
KEEP_CONFIDENCE = "high"
KEEP_MIN_TASKS = 2
# A lesson in the prompt that no task of its role backed or cited in this many of the
# role's tasks leaves the prompt for `archived.yaml`: `archive_due` is the only comparison.
ARCHIVE_AFTER = 20
# A lesson starts at `SCORE_START`; each exclusive task that ran with it and returned nothing
# in its category adds one helpful (at most `HELPFUL_CAP`), each exclusive return adds one
# harmful. `score` is the only place the two counters are combined.
SCORE_START = 2
HELPFUL_CAP = 3
# Why an item left the prompt: the only texts an `Archived.reason` is written with here.
ARCHIVE_STALE: Final = "stale"
ARCHIVE_SCORE: Final = "score"
ArchiveCause = Literal["stale", "score"]

Confidence = Literal["low", "medium", "high"]
CONFIDENCES: tuple[str, ...] = get_args(Confidence)


@dataclass(frozen=True)
class Item:
    id: str
    lesson: str
    category: str
    # The section hash the item first appeared under, or "empty" when the playbook was.
    since: str
    # The tasks that cited it, once each; `seen` is never stored.
    seen_in: tuple[str, ...]
    added_at: str
    # Optional on read (an item written before ADR-0056 has neither): the day a task last
    # backed or cited it, and the day the item reached a prompt, from the merge of the
    # candidate PR that carried it (`playbook_candidates.in_prompt_since`), never from
    # `added_at`. An item with no `in_prompt_since` has not been in a prompt, so it never ages.
    # `touched` is the only writer of `last_applied` on an existing item: on an item with both
    # empty (a legacy one) it also sets `in_prompt_since` to `added_at`, so a first bump
    # cannot make a lesson that is already in prompts look never landed.
    last_applied: str = ""
    in_prompt_since: str = ""
    # Counters of the tasks that ran with it (see `score_task`), and the `_mark` of the last
    # task that was scored, so a task counts once. All three are omitted at their default.
    helpful: int = 0
    harmful: int = 0
    scored_until: str = ""

    @property
    def seen(self) -> int:
        return len(self.seen_in)


@dataclass(frozen=True)
class Playbook:
    slug: str
    items: tuple[Item, ...] = ()


@dataclass(frozen=True)
class Pending:
    """A rated lesson that did not pass `keep` yet: it waits in `candidates.yaml`, outside
    every prompt, collecting the tasks that cite it. `sources` is every kind of fact that
    backed it, so `keep` can tell a lesson only people taught from one the reviews did."""

    slug: str
    category: str
    lesson: str
    confidence: Confidence
    seen_in: tuple[str, ...]
    sources: tuple[str, ...]
    added_at: str
    # Set only on a lesson a cap demotion sent back here: how many tasks had cited it then.
    # `keep` alone reads it, so the lesson returns only when a new task cites it.
    demoted_at_seen: int | None = None

    @property
    def seen(self) -> int:
        return len(self.seen_in)


@dataclass(frozen=True)
class Archived:
    """An item that left the prompt without being deleted: restored by an `add` that
    matches it, keeping its id and its `seen_in`."""

    item: Item
    reason: str
    archived_at: str


def keep(
    confidence: Confidence,
    seen: int,
    sources: Collection[str],
    *,
    demoted_at_seen: int | None = None,
) -> bool:
    """Whether a rated lesson enters the playbook: confidence is `KEEP_CONFIDENCE`, or it
    appeared in `KEEP_MIN_TASKS` tasks. A lesson only human decisions back needs the tasks
    whatever its confidence: one escalation can be about that task alone. A lesson a cap
    demotion sent back (`demoted_at_seen`) waits until a task it had not counted cites it."""
    if demoted_at_seen is not None and seen <= demoted_at_seen:
        return False
    if sources and all(source == "human_decision" for source in sources):
        return seen >= KEEP_MIN_TASKS
    return confidence == KEEP_CONFIDENCE or seen >= KEEP_MIN_TASKS


def score(item: Item) -> int:
    """The lesson's score: `SCORE_START` plus what helped minus what harmed."""
    return SCORE_START + item.helpful - item.harmful


def day(text: str) -> str:
    """The calendar day of a date or an instant: the only way the two are compared."""
    return text[:10]


def archive_due(item: Item, role_tasks_since: int | None) -> ArchiveCause | None:
    """Why `item` leaves the prompt, or `None`. `score`: its score is 0 or less, whether or
    not it ever reached a prompt. `stale`: it has been in one (`in_prompt_since`), the role
    ran `ARCHIVE_AFTER` tasks since (`role_tasks_since`, `None` when unknown), and no merge or
    bump moved `last_applied` past the day it entered."""
    if score(item) <= 0:
        return ARCHIVE_SCORE
    if role_tasks_since is None or not item.in_prompt_since:
        return None
    if role_tasks_since >= ARCHIVE_AFTER and not day(item.last_applied) > day(item.in_prompt_since):
        return ARCHIVE_STALE
    return None


def _number(item_id: str) -> tuple[int, str]:
    tail = item_id.rpartition("-")[2]
    return (int(tail), item_id) if tail.isdigit() else (10**9, item_id)


def section(playbook: Playbook) -> str:
    """What the role's prompt carries: nothing for an empty playbook, otherwise a titled
    list, one `- lesson (category)` line per item in id order."""
    if not playbook.items:
        return ""
    lines = [
        f"- {i.lesson} ({i.category})" for i in sorted(playbook.items, key=lambda i: _number(i.id))
    ]
    return SECTION_TITLE + "\n" + "\n".join(lines)


def over_cap(playbook: Playbook) -> bool:
    """Whether the playbook exceeds the role cap: more than `PLAYBOOK_MAX_ITEMS` items or a
    section longer than `PLAYBOOK_MAX_CHARS`. The only place the cap is compared. The
    character axis is a backstop for hand-edited files: through validated lessons (at most
    `LESSON_MAX_CHARS` each) 15 items stay near 4,100 characters."""
    return len(playbook.items) > PLAYBOOK_MAX_ITEMS or len(section(playbook)) > PLAYBOOK_MAX_CHARS


def in_grace(item: Item, role_tasks_since: Mapping[str, int], *, rewording: bool = False) -> bool:
    """Whether `item` is too young for the caller to act on, from one count of `GRACE_TASKS`
    (the only place it is compared): its role ran fewer than that many tasks since it
    reached a prompt (`in_prompt_since`).

    The default reading is for demotion: an item that never reached a prompt, or whose id is
    not in `role_tasks_since`, is young and never demoted. With `rewording=True` it is the
    reading of a merge, which may reword only a young lesson: a never-landed item
    (`last_applied` set, no `in_prompt_since`) is young, but a legacy item (both empty) and a
    landed one with no count are frozen. Known limit: an item that reached a prompt after
    ADR-0056 without a recorded `in_prompt_since` reads as never landed."""
    if not item.in_prompt_since:
        return bool(item.last_applied) if rewording else True
    if item.id not in role_tasks_since:
        return not rewording
    return role_tasks_since[item.id] < GRACE_TASKS


def touched(item: Item, now: str) -> Item:
    """`item` as a task backed or cited it today: the only way `last_applied` is written
    on an existing item. A legacy item (both dates empty) also gets `in_prompt_since` =
    `added_at`, so it starts aging from this touch and stays out of grace."""
    if not item.last_applied and not item.in_prompt_since:
        return replace(item, last_applied=now, in_prompt_since=item.added_at)
    return replace(item, last_applied=now)


def demotion_pick(
    playbook: Playbook,
    role_tasks_since: Mapping[str, int],
    score: Callable[[Item], int] | None = None,
) -> str | None:
    """The id of the item to demote, or `None` when every item is in grace: among the items
    out of grace, the lowest `score` (`None` scores every item equal), then the oldest
    `in_prompt_since`, then the id number (never plain string order, so x-2 precedes x-10).
    `role_tasks_since` is keyed by item id and is a different map from `archive_stale`'s
    `(int, bool)` one: the caller must take the int from the same count."""
    due = [i for i in playbook.items if not in_grace(i, role_tasks_since)]
    if not due:
        return None
    rank = score or (lambda _item: 0)
    return min(due, key=lambda i: (rank(i), i.in_prompt_since, _number(i.id))).id


def demote(item: Item, slug: str) -> Pending:
    """The candidate an item becomes when the cap takes it out of the prompt: low confidence,
    no sources, the tasks that had cited it, and `demoted_at_seen` so `keep` waits for one
    more."""
    return Pending(
        slug=slug,
        category=item.category,
        lesson=item.lesson,
        confidence="low",
        seen_in=item.seen_in,
        sources=(),
        added_at=item.added_at,
        demoted_at_seen=len(item.seen_in),
    )


_ITEM_KEYS = ("id", "lesson", "category", "since", "seen_in", "added_at")
_ITEM_OPTIONAL = ("last_applied", "in_prompt_since", "helpful", "harmful", "scored_until")
_ITEM_COUNTERS = ("helpful", "harmful")


def item_data(item: Item) -> dict[str, Any]:
    """An item as the file carries it: the optional keys only when set, so a file with
    none of them is byte-identical to one written before."""
    data: dict[str, Any] = {
        "id": item.id,
        "lesson": item.lesson,
        "category": item.category,
        "since": item.since,
        "seen_in": list(item.seen_in),
        "added_at": item.added_at,
    }
    if item.last_applied:
        data["last_applied"] = item.last_applied
    if item.in_prompt_since:
        data["in_prompt_since"] = item.in_prompt_since
    if item.helpful:
        data["helpful"] = item.helpful
    if item.harmful:
        data["harmful"] = item.harmful
    if item.scored_until:
        data["scored_until"] = item.scored_until
    return data


def render_file(playbook: Playbook, invalid: Sequence[Invalid] = ()) -> str:
    """The playbook file's text: deterministic, so a diff shows only the delta. The entries
    a tolerant read skipped (`invalid`) go back after the valid items, as they were loaded."""
    text: str = yaml.safe_dump(
        {"items": [*(item_data(i) for i in playbook.items), *(e.raw for e in invalid)]},
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=10**6,
    )
    return text


# ---- reading: strict and tolerant ----------------------------------------------------

# Why one entry of a playbook, candidates or archived file is refused: the only such set.
Reason = Literal[
    "not_a_mapping",
    "unknown_key",
    "missing_key",
    "wrong_type",
    "bad_count",
    "bad_scored_until",
    "lesson_refused",
    "unknown_category",
    "unknown_confidence",
    "duplicate_id",
]


class MalformedEntry(ValueError):
    """One entry that cannot be read: its message says what, `reason` is the fixed code."""

    def __init__(self, message: str, reason: Reason) -> None:
        super().__init__(message)
        self.reason: Reason = reason


@dataclass(frozen=True)
class Invalid:
    """An entry a tolerant reader skipped: `id` only when it is printable (else empty),
    its 1-based `position` and `raw`, the whole entry as loaded from YAML."""

    id: str
    position: int
    reason: Reason
    raw: object


@dataclass(frozen=True)
class Reserved:
    """What the skipped and the archived entries of a role still protect: `ids` are never
    assigned again, `lessons` (normalised) are never added or reworded into."""

    ids: frozenset[str] = frozenset()
    lessons: frozenset[str] = frozenset()


_READABLE_NUMBER = re.compile("[0-9]{1,9}")


def raw_id_and_lesson(raw: object) -> tuple[str, str]:
    """The id and the lesson of `Invalid.raw`, each empty when unreadable: an id is text
    whose tail is at most 9 ASCII digits, a lesson any text that is not blank, whether or not
    `lesson_refusal` would take it. Never raises: `raw` is whatever the YAML held."""
    if not isinstance(raw, dict):
        return "", ""
    item_id, lesson = raw.get("id"), raw.get("lesson")
    if not (isinstance(item_id, str) and _READABLE_NUMBER.fullmatch(item_id.rpartition("-")[2])):
        item_id = ""
    if not (isinstance(lesson, str) and lesson.strip()):
        lesson = ""
    return item_id, lesson


def reserved_for(
    slug: str,
    invalid: Sequence[Invalid],
    archived: Sequence[Archived],
    invalid_archived: Sequence[Invalid],
) -> Reserved:
    """What the role `slug` may not take again, from the skipped entries of its playbook
    (`invalid`) and the whole archive. Ids: those of its skipped entries and of every
    archived row. Lessons: only skipped entries', since an add restores a valid archived row
    by matching its lesson. A skipped entry of the playbook is the role's whatever its id
    says; a skipped archived row is the role of its id, or every role's when its id names
    none."""
    own = [raw_id_and_lesson(e.raw) for e in invalid]
    shelved = [raw_id_and_lesson(e.raw) for e in invalid_archived]
    ids = [a.item.id for a in archived] + [item_id for item_id, _ in (*own, *shelved)]
    lessons = [lesson for _, lesson in own]
    for item_id, lesson in shelved:
        role = item_id.rpartition("-")[0]
        if role == slug or role not in PLAYBOOK_ROLES:
            lessons.append(lesson)
    return Reserved(frozenset(i for i in ids if i), frozenset(normalise(t) for t in lessons if t))


@dataclass(frozen=True)
class Reading:
    """What `read` got out of a playbook file: the valid items, and the rest apart, so
    nothing that renders a playbook can see them."""

    playbook: Playbook
    invalid: tuple[Invalid, ...]


def printable_id(value: object) -> str:
    """`value` when it is `<slug>-<n>` for a role with a playbook, else empty: an id is
    model text, and only this form may be printed."""
    if not isinstance(value, str):
        return ""
    slug, _, number = value.rpartition("-")
    return value if slug in PLAYBOOK_ROLES and re.fullmatch("[0-9]+", number) else ""


def sift[Row](
    entries: Iterable[object],
    row: Callable[[object], Row],
    id_of: Callable[[object], str],
) -> tuple[list[Row], tuple[Invalid, ...]]:
    """The rows `row` accepts, and each entry it refuses as `Invalid`, in file order."""
    rows: list[Row] = []
    invalid: list[Invalid] = []
    for position, entry in enumerate(entries, 1):
        try:
            rows.append(row(entry))
        except MalformedEntry as error:
            invalid.append(Invalid(id_of(entry), position, error.reason, entry))
    return rows, tuple(invalid)


def report_line(file: str, skipped: Invalid) -> str:
    """The one line that reports a skipped entry: nothing from the entry but its id."""
    which = f"item {skipped.id}" if skipped.id else f"item at position {skipped.position}"
    return f"agentic: playbook {file}: {which} skipped: {skipped.reason}"


def parse(text: str, slug: str) -> Playbook:
    """Read a playbook file. Empty text is an empty playbook; a file that is not one, or
    holds one bad item, raises `ValueError` naming the problem, never a partial read."""
    row = _unique_items(slug)
    return Playbook(slug=slug, items=tuple(row(entry) for entry in _entries(text, slug)))


def read(text: str, slug: str) -> Reading:
    """`parse` that skips a bad item and lists it in `invalid`; a file that is not a
    playbook still raises `ValueError`."""
    items, invalid = sift(_entries(text, slug), _unique_items(slug), _item_id)
    return Reading(Playbook(slug=slug, items=tuple(items)), invalid)


def _entries(text: str, slug: str) -> list[object]:
    """The file-level checks: the raw entries of a playbook file."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError(f"playbook {slug}: not valid YAML: {error}") from error
    if data is None:
        return []
    if not isinstance(data, dict):
        raise ValueError(f"playbook {slug}: the file is not a mapping")
    unknown = sorted(str(k) for k in data if k != "items")
    if unknown:
        raise ValueError(f"playbook {slug}: unknown key {unknown[0]}")
    raw = data.get("items") or []
    if not isinstance(raw, list):
        raise ValueError(f"playbook {slug}: items is not a list")
    return raw


def _unique_items(slug: str) -> Callable[[object], Item]:
    """`parse_item` over one file: an id already taken by an accepted item is refused."""
    taken: set[str] = set()

    def row(entry: object) -> Item:
        item = parse_item(entry, slug)
        if item.id in taken:
            raise MalformedEntry(f"playbook {slug}: duplicate id {item.id}", "duplicate_id")
        taken.add(item.id)
        return item

    return row


def _item_id(entry: object) -> str:
    return printable_id(entry.get("id")) if isinstance(entry, dict) else ""


def parse_item(entry: Any, slug: str) -> Item:
    """One item of a playbook or of `archived.yaml`; `MalformedEntry` names what is wrong."""
    if not isinstance(entry, dict):
        raise MalformedEntry(f"playbook {slug}: an item is not a mapping", "not_a_mapping")
    label = entry.get("id", "?")
    at = f"playbook {slug}: item {label}"
    unknown = sorted(str(k) for k in entry if k not in (*_ITEM_KEYS, *_ITEM_OPTIONAL))
    if unknown:
        raise MalformedEntry(f"{at} has unknown key {unknown[0]}", "unknown_key")
    missing = [k for k in _ITEM_KEYS if k not in entry]
    if missing:
        raise MalformedEntry(f"{at} is missing {missing[0]}", "missing_key")
    for key in (*_ITEM_KEYS, *(k for k in _ITEM_OPTIONAL if k in entry)):
        if key in _ITEM_COUNTERS:
            count = entry[key]
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise MalformedEntry(f"{at}: {key} is not a whole number of 0 or more", "bad_count")
        elif key != "seen_in" and not isinstance(entry[key], str):
            raise MalformedEntry(f"{at}: {key} is not text", "wrong_type")
    if entry.get("scored_until") and "|" not in entry["scored_until"]:
        raise MalformedEntry(f"{at}: scored_until is not ended|task_id", "bad_scored_until")
    seen = entry["seen_in"]
    if not isinstance(seen, list) or not all(isinstance(t, str) for t in seen):
        raise MalformedEntry(f"{at}: seen_in is not a list of task ids", "wrong_type")
    if refusal := lesson_refusal(entry["lesson"]):
        raise MalformedEntry(f"{at}: {refusal}", "lesson_refused")
    if entry["category"] not in LESSON_CATEGORIES:
        raise MalformedEntry(f"{at}: category {entry['category']} is unknown", "unknown_category")
    return Item(
        id=entry["id"],
        lesson=entry["lesson"].strip(),
        category=entry["category"],
        since=entry["since"],
        seen_in=tuple(dict.fromkeys(seen)),
        added_at=entry["added_at"],
        last_applied=entry.get("last_applied", ""),
        in_prompt_since=entry.get("in_prompt_since", ""),
        helpful=entry.get("helpful", 0),
        harmful=entry.get("harmful", 0),
        scored_until=entry.get("scored_until", ""),
    )


# ---- the curator ---------------------------------------------------------------------


@dataclass(frozen=True)
class Delta:
    """One change the reflector proposes. `lesson` is for add and merge (a merge with no
    wording only adds tasks), `item_id` for every op but add, `tasks` the task ids it
    cites; `noop` and `contradicts` record that a closed task confirmed or contradicted the
    item and change no state. `confidence` is the model's
    own rating that the lesson is general (a delta that states none is read as it was
    before ADR-0056: kept), `scope` where it goes (`system` becomes an issue, never a
    playbook line), `decision` the `Decision N` a human-decision lesson cites."""

    op: Literal["add", "merge", "bump", "retire", "noop", "contradicts"]
    slug: str
    category: str = ""
    lesson: str = ""
    item_id: str = ""
    tasks: tuple[str, ...] = ()
    confidence: Confidence = "high"
    scope: Literal["product", "system"] = "product"
    decision: int = 0


def merge_into(
    item_id: str, task: str, *, slug: str, category: str = "", wording: str | None = None
) -> Delta:
    """A merge of `task` into the item `item_id`, with new `wording` only if given."""
    return Delta(
        op="merge",
        slug=slug,
        category=category,
        lesson=wording or "",
        item_id=item_id,
        tasks=(task,),
    )


def noop(item_id: str, task: str, *, slug: str) -> Delta:
    """`task` closed and left the item `item_id` as it was: nothing changes."""
    return Delta(op="noop", slug=slug, item_id=item_id, tasks=(task,))


def contradicts(item_id: str, task: str, *, slug: str) -> Delta:
    """`task` closed against the item `item_id`: recorded, nothing changes."""
    return Delta(op="contradicts", slug=slug, item_id=item_id, tasks=(task,))


@dataclass(frozen=True)
class CitationFacts:
    """The task store as `citation_missing` reads it: whether it was `readable`, the ids of
    the `tasks` it holds and of the closed `escalations`. Within one `apply` call, the
    tasks that `evidence` marks closed are present too."""

    readable: bool
    tasks: frozenset[str]
    escalations: frozenset[str]


def citation_missing(item: Item | Pending, facts: CitationFacts | None) -> bool:
    """Whether the evidence of `item` is gone: the store was readable and none of the
    tasks it cites is a task or a closed escalation in it. `None` or an unreadable store
    drops nothing, and neither does an item that cites nothing."""
    if facts is None or not facts.readable or not item.seen_in:
        return False
    present = facts.tasks | facts.escalations
    return not any(t in present for t in item.seen_in)


@dataclass(frozen=True)
class Evidence:
    """What `apply` knows of one cited task, read by code from the closed document:
    whether it closed, its type, its `backings`, its human `decisions` by number (text)
    and the slugs that `ran` in it. `return_history` is the entries as the document keeps
    them; each one that `return_backing` names counts as a `return` backing, so evidence
    written before ADR-0056 reads the same."""

    closed: bool
    task_type: str
    return_history: Sequence[Mapping[str, Any]] = ()
    backings: Sequence[Backing] = ()
    decisions: Mapping[int, str] = field(default_factory=dict)
    ran: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Rejected:
    """A lesson a human refused (closing the candidate PR, or taking it out of the file
    before merging): `lesson` is the normalised text."""

    slug: str
    category: str
    lesson: str


@dataclass(frozen=True)
class Refusal:
    delta: Delta
    reason: str


_NO_COUNTS: Mapping[str, int] = MappingProxyType({})
_NOTHING_RESERVED = Reserved()
_RESERVED_LESSON = "the lesson belongs to an entry that was not read"


@dataclass(frozen=True)
class Demotion:
    """A lesson an add took out of the playbook to make room, and the delta that did it."""

    item_id: str
    by: Delta


@dataclass(frozen=True)
class Applied:
    """`applied` carries the effective deltas: an add that matched an existing item is
    recorded as the bump it became, so a summary counts what really happened. An add
    that promoted a candidate or restored an archived item stays an `add` and keeps the
    `seen_in` it had. `held` are the adds that wait in `candidates`: `keep` sent them
    there, or (`capped`, a subset of `held`) the cap had no lesson out of grace to demote.
    `demoted` lists every lesson an add sent back to `candidates`; `candidates` and
    `archived` are the whole lists after the run."""

    playbook: Playbook
    applied: tuple[Delta, ...] = ()
    refused: tuple[Refusal, ...] = ()
    held: tuple[Delta, ...] = ()
    candidates: tuple[Pending, ...] = ()
    archived: tuple[Archived, ...] = ()
    demoted: tuple[Demotion, ...] = ()
    capped: tuple[Delta, ...] = ()


@dataclass(frozen=True)
class _Shelves:
    """What one run of the curator carries from delta to delta. `high_water` is the highest
    id number the run has seen or given out, so a demotion never frees a number for reuse."""

    playbook: Playbook
    candidates: tuple[Pending, ...]
    archived: tuple[Archived, ...]
    high_water: int
    reserved_lessons: frozenset[str] = frozenset()
    demotions: tuple[Demotion, ...] = ()
    capped: tuple[Delta, ...] = ()


def apply(
    playbook: Playbook,
    deltas: Sequence[Delta],
    evidence: Mapping[str, Evidence],
    rejected: Sequence[Rejected],
    *,
    section_hash: str,
    now: str,
    candidates: Sequence[Pending] = (),
    archived: Sequence[Archived] = (),
    role_tasks_since: Mapping[str, int] = _NO_COUNTS,
    score: Callable[[Item], int] | None = None,
    facts: CitationFacts | None = None,
    reserved: Reserved = _NOTHING_RESERVED,
) -> Applied:
    """Fold `deltas` into `playbook`, one at a time, each against the playbook the
    earlier ones left. Never mutates, never touches an item a delta does not name.
    `section_hash` is what a new item records as `since`; `now` is stored as `added_at`
    and `last_applied`. An add `keep` does not pass goes to `candidates`. An add that
    would pass the cap demotes lessons out of grace (`role_tasks_since`, `score`) until it
    fits; when it cannot fit it waits in `candidates` and the playbook stays as it was.
    `role_tasks_since` also decides whether a merge may reword (`in_grace`; an id it lacks is
    out of grace for a merge); `facts` is what `citation_missing` reads, `None` when the task
    store was not read. `reserved` is what entries outside `playbook` still protect: no add
    takes one of its ids, and no add or merge rewording repeats one of its lessons. It does
    not count towards the cap."""
    if facts is not None:
        closed = frozenset(t for t, e in evidence.items() if e.closed)
        facts = replace(facts, tasks=facts.tasks | closed)
    high_water = _highest(
        (*(i.id for i in playbook.items), *(a.item.id for a in archived), *reserved.ids)
    )
    current = _Shelves(playbook, tuple(candidates), tuple(archived), high_water, reserved.lessons)
    applied: list[Delta] = []
    refused: list[Refusal] = []
    held: list[Delta] = []
    for delta in deltas:
        outcome = _apply_one(
            current, delta, evidence, rejected, section_hash, now, role_tasks_since, score, facts
        )
        if isinstance(outcome, str):
            refused.append(Refusal(delta, outcome))
            continue
        current, effective, waits = outcome
        (held if waits else applied).append(effective)
    return Applied(
        current.playbook,
        tuple(applied),
        tuple(refused),
        tuple(held),
        current.candidates,
        current.archived,
        current.demotions,
        current.capped,
    )


def _highest(ids: Iterable[str]) -> int:
    """The highest id number among `ids`; an id without one counts for nothing."""
    return max((n for n in (_number(i)[0] for i in ids) if n < 10**9), default=0)


def _apply_one(
    shelves: _Shelves,
    delta: Delta,
    evidence: Mapping[str, Evidence],
    rejected: Sequence[Rejected],
    section_hash: str,
    now: str,
    role_tasks_since: Mapping[str, int],
    score: Callable[[Item], int] | None,
    facts: CitationFacts | None,
) -> str | tuple[_Shelves, Delta, bool]:
    playbook = shelves.playbook
    if delta.slug != playbook.slug:
        return f"the delta is for slug {delta.slug}, this is {playbook.slug}"
    if delta.op == "add":
        return _add(
            shelves, delta, evidence, rejected, section_hash, now, role_tasks_since, score, facts
        )
    target = next((i for i in playbook.items if i.id == delta.item_id), None)
    if target is None:
        return f"there is no item {delta.item_id!r}"
    if delta.op == "retire":
        return replace(shelves, playbook=_replace_items(playbook, target, None)), delta, False
    if delta.op in ("noop", "contradicts"):
        why = _closed_refusal(delta.tasks, evidence)
        return why if why else (shelves, delta, False)
    if delta.category and delta.category != target.category:
        return f"the delta's category is not the item's ({target.category})"
    new_ids = tuple(t for t in dict.fromkeys(delta.tasks) if t not in target.seen_in)
    lesson = target.lesson
    effective = delta
    if delta.op == "merge":
        # The only place a delta writes `lesson`: wording applies inside the grace period
        # only; out of it the merge adds tasks and the wording is dropped.
        wording = delta.lesson.strip()
        if wording and (why := lesson_refusal(delta.lesson)):
            return why
        if wording and in_grace(target, role_tasks_since, rewording=True):
            lesson = wording
        effective = replace(delta, lesson=lesson if lesson != target.lesson else "")
    if new_ids:
        checked = _evidence_check(
            delta.slug, target.category, new_ids, evidence, lesson, delta.decision
        )
        if checked.why:
            return checked.why
    if delta.op == "merge":
        if lesson != target.lesson:
            if _is_rejected(rejected, delta.slug, target.category, lesson):
                return "the lesson was rejected before"
            if normalise(lesson) in shelves.reserved_lessons:
                return _RESERVED_LESSON
            twin = next(
                (
                    i
                    for i in playbook.items
                    if i.id != target.id and normalise(i.lesson) == normalise(lesson)
                ),
                None,
            )
            if twin:
                return f"the lesson duplicates {twin.id}"
        elif not new_ids:
            return "nothing to merge: no wording and every cited task is already counted"
    elif not new_ids:
        return "nothing to bump: every cited task is already counted"
    merged = replace(target, lesson=lesson, seen_in=target.seen_in + new_ids)
    if new_ids:
        merged = touched(merged, now)
    return replace(shelves, playbook=_replace_items(playbook, target, merged)), effective, False


def _closed_refusal(tasks: Sequence[str], evidence: Mapping[str, Evidence]) -> str | None:
    """Why `tasks` cannot be witnessed by a `noop` or `contradicts`: none cited, or one
    unknown or not closed."""
    if not tasks:
        return "the delta cites no task"
    for task in tasks:
        known = evidence.get(task)
        if known is None:
            return f"task {task} has no evidence"
        if not known.closed:
            return f"task {task} is not closed"
    return None


def _add(
    shelves: _Shelves,
    delta: Delta,
    evidence: Mapping[str, Evidence],
    rejected: Sequence[Rejected],
    section_hash: str,
    now: str,
    role_tasks_since: Mapping[str, int],
    score: Callable[[Item], int] | None,
    facts: CitationFacts | None,
) -> str | tuple[_Shelves, Delta, bool]:
    playbook = shelves.playbook
    if delta.category not in LESSON_CATEGORIES:
        return f"the category {delta.category!r} is not a lesson category"
    if why := lesson_refusal(delta.lesson):
        return why
    lesson = delta.lesson.strip()
    if _is_rejected(rejected, delta.slug, delta.category, lesson):
        return "the lesson was rejected before"
    if normalise(lesson) in shelves.reserved_lessons:
        return _RESERVED_LESSON
    cited = tuple(dict.fromkeys(delta.tasks))
    checked = _evidence_check(delta.slug, delta.category, cited, evidence, lesson, delta.decision)
    if checked.why:
        return checked.why
    # Only a task that carries a matching backing counts toward `seen`: padding a citation
    # with an unbacked closed task cannot satisfy `KEEP_MIN_TASKS`.
    tasks, sources = checked.backed, checked.sources
    text = normalise(lesson)
    same = next((i for i in playbook.items if normalise(i.lesson) == text), None)
    if same is not None:
        new_ids = tuple(t for t in tasks if t not in same.seen_in)
        if not new_ids:
            return f"nothing to bump on {same.id}: every cited task is already counted"
        bumped = touched(replace(same, seen_in=same.seen_in + new_ids), now)
        effective = replace(delta, op="bump", item_id=same.id)
        return replace(shelves, playbook=_replace_items(playbook, same, bumped)), effective, False
    found = next(
        (
            p
            for p in shelves.candidates
            if p.slug == delta.slug and normalise(p.lesson) == text and p.category == delta.category
        ),
        None,
    )
    # A waiting candidate whose evidence is gone starts over with only the new evidence, as a
    # plain candidate: the demotion mark counted tasks that no longer exist.
    waiting = found
    if found is not None and citation_missing(found, facts):
        waiting = replace(found, seen_in=(), sources=(), demoted_at_seen=None)
    if waiting is not None and all(t in waiting.seen_in for t in tasks):
        return "nothing to add: the candidate already counts every cited task"
    # A record whose evidence is gone stays archived but is not restored.
    shelf = next(
        (
            a
            for a in shelves.archived
            if normalise(a.item.lesson) == text
            and a.item.category == delta.category
            and a.item.id.rpartition("-")[0] == delta.slug
            and not citation_missing(a.item, facts)
        ),
        None,
    )
    # Back after a score archive only on evidence it did not have: a task already in its
    # `seen_in` is not new, and the waiting candidate's tasks are filtered alike.
    scored_out = shelf is not None and shelf.reason == ARCHIVE_SCORE
    known = shelf.item.seen_in if shelf is not None and scored_out else ()
    tasks = tuple(t for t in tasks if t not in known)
    if scored_out and shelf is not None and not tasks:
        return f"nothing to add on {shelf.item.id}: every cited task is already counted"
    waiting_seen = tuple(t for t in (waiting.seen_in if waiting else ()) if t not in known)
    seen_in = tuple(dict.fromkeys((*waiting_seen, *tasks)))
    all_sources = tuple(sorted({*(waiting.sources if waiting else ()), *sources}))
    confidence = _top(delta.confidence, waiting.confidence if waiting else "low")
    demoted_at_seen = waiting.demoted_at_seen if waiting else None
    others = tuple(p for p in shelves.candidates if p is not found)
    if waiting is None:
        pending = Pending(delta.slug, delta.category, lesson, confidence, seen_in, all_sources, now)
        waits = (*shelves.candidates, pending)
    else:
        grown = replace(waiting, confidence=confidence, seen_in=seen_in, sources=all_sources)
        waits = tuple(grown if p is found else p for p in shelves.candidates)
    held = replace(shelves, candidates=waits)
    capped = replace(held, capped=(*held.capped, delta))
    passes = keep(confidence, len(seen_in), all_sources, demoted_at_seen=demoted_at_seen)
    if shelf is not None and (passes or not scored_out):
        # A restore keeps the id and the `seen_in` it had, plus the tasks this add cites;
        # whatever its cause, it starts counting again from nothing.
        carried = replace(shelf.item, seen_in=tuple(dict.fromkeys((*shelf.item.seen_in, *seen_in))))
        restored = replace(
            touched(carried, now), in_prompt_since="", helpful=0, harmful=0, scored_until=""
        )
        off_shelf = replace(
            shelves,
            candidates=others,
            archived=tuple(a for a in shelves.archived if a is not shelf),
        )
        placed = _place(off_shelf, restored, delta, role_tasks_since, score)
        return (placed, delta, False) if placed else (capped, delta, True)
    if not passes:
        return held, delta, True
    on_shelves = _highest(i.id for i in (*playbook.items, *(a.item for a in shelves.archived)))
    item = Item(
        id=f"{playbook.slug}-{max(shelves.high_water, on_shelves) + 1}",
        lesson=lesson,
        category=delta.category,
        since=section_hash,
        seen_in=seen_in,
        added_at=now,
        last_applied=now,
    )
    placed = _place(replace(shelves, candidates=others), item, delta, role_tasks_since, score)
    return (placed, delta, False) if placed else (capped, delta, True)


def _place(
    shelves: _Shelves,
    newcomer: Item,
    delta: Delta,
    role_tasks_since: Mapping[str, int],
    score: Callable[[Item], int] | None,
) -> _Shelves | None:
    """The shelves with `newcomer` in the playbook, after demoting lessons out of grace
    until the cap holds; `None`, with nothing changed, when no lesson is left to demote.
    `newcomer` has no `in_prompt_since`, so it is in grace and never its own victim."""
    plan = Playbook(shelves.playbook.slug, shelves.playbook.items + (newcomer,))
    candidates = shelves.candidates
    demotions = shelves.demotions
    high_water = max(shelves.high_water, _highest([newcomer.id]))
    while over_cap(plan):
        pick = demotion_pick(plan, role_tasks_since, score)
        if pick is None:
            return None
        victim = next(i for i in plan.items if i.id == pick)
        plan = _replace_items(plan, victim, None)
        candidates = _shelve(candidates, demote(victim, plan.slug))
        demotions = (*demotions, Demotion(pick, delta))
        high_water = max(high_water, _highest([pick]))
    return replace(
        shelves,
        playbook=plan,
        candidates=candidates,
        high_water=high_water,
        demotions=demotions,
    )


def _shelve(candidates: tuple[Pending, ...], pending: Pending) -> tuple[Pending, ...]:
    """`pending` among `candidates`: folded into a twin (same slug, category and normalised
    text) with the union of `seen_in` and the larger `demoted_at_seen`, the twin's
    confidence and sources kept; otherwise appended."""
    text = normalise(pending.lesson)
    twin = next(
        (
            p
            for p in candidates
            if p.slug == pending.slug
            and p.category == pending.category
            and normalise(p.lesson) == text
        ),
        None,
    )
    if twin is None:
        return (*candidates, pending)
    marks = [m for m in (twin.demoted_at_seen, pending.demoted_at_seen) if m is not None]
    folded = replace(
        twin,
        seen_in=tuple(dict.fromkeys((*twin.seen_in, *pending.seen_in))),
        demoted_at_seen=max(marks, default=None),
    )
    return tuple(folded if p is twin else p for p in candidates)


def _top(first: Confidence, second: Confidence) -> Confidence:
    return first if CONFIDENCES.index(first) >= CONFIDENCES.index(second) else second


def archive_stale(
    playbook: Playbook,
    archived: Sequence[Archived],
    aging: Mapping[str, int],
    *,
    now: str,
) -> tuple[Playbook, tuple[Archived, ...]]:
    """Move every item `archive_due` says is due out of the playbook, into the archive
    with its cause as the reason; nothing is deleted. `aging` maps an item id to the role's
    tasks since it entered a prompt; an item it does not name has no count, so only the
    `score` cause can reach it."""
    due = [(i, cause) for i in playbook.items if (cause := archive_due(i, aging.get(i.id)))]
    if not due:
        return playbook, tuple(archived)
    gone = {i.id for i, _ in due}
    kept = Playbook(playbook.slug, tuple(i for i in playbook.items if i.id not in gone))
    return kept, (*archived, *(Archived(i, cause, now) for i, cause in due))


def returned_categories(
    entries: Sequence[Mapping[str, Any]], task_type: str, slug: str
) -> frozenset[str]:
    """The categories of the task's returns that `return_backing` attributes to `slug`:
    every pair counts, not only the Tech Lead's review (`accountable`)."""
    backings = (return_backing(entry, task_type) for entry in entries)
    return frozenset(b.category for b in backings if b is not None and b.slug == slug)


@dataclass(frozen=True)
class ScoredTask:
    """The facts of one closed task of the role that `score_task` reads, built by the caller:
    `ended` is its last run's end (empty while unreadable), `first_run_at` the start of its
    first run of the role, `playbook_changed` whether the task changed the role's playbook,
    `returned` the lesson categories its returns are attributable to."""

    task_id: str
    ended: str
    first_run_at: str
    playbook_changed: bool
    returned: frozenset[str]


@dataclass(frozen=True)
class Scored:
    """The playbook after the task, and whether a lesson the task covers was shared by 2 or
    more lessons of the role, so no counter could move (the caller prints it)."""

    playbook: Playbook
    unattributed: bool


def _mark(ended: str, task_id: str) -> str:
    return f"{ended}|{task_id}"


def _after_mark(item: Item, ended: str, task_id: str) -> bool:
    """Whether the task is later than the last one `item` was scored on, by `(ended, id)`."""
    if not item.scored_until:
        return True
    mark_ended, _, mark_id = item.scored_until.partition("|")
    return (ended, task_id) > (mark_ended, mark_id)


def score_task(playbook: Playbook, task: ScoredTask) -> Scored:
    """Move the counters for one closed task. A lesson counts the task when it was in the
    prompt the task ran with and the task did not change the playbook; it moves only when no
    other lesson of the role has its category: a return in it is `harmful`, none is `helpful`
    (up to `HELPFUL_CAP`). A lesson sharing its category moves nothing."""
    if not task.ended:
        return Scored(playbook, False)
    mark = _mark(task.ended, task.task_id)
    unattributed = False
    items: list[Item] = []
    for item in playbook.items:
        eligible = bool(
            item.in_prompt_since
            and task.first_run_at > item.in_prompt_since
            and not task.playbook_changed
            and _after_mark(item, task.ended, task.task_id)
        )
        if not eligible:
            items.append(item)
            continue
        if sum(1 for other in playbook.items if other.category == item.category) > 1:
            unattributed = True
            items.append(replace(item, scored_until=mark))
        elif item.category in task.returned:
            items.append(replace(item, harmful=item.harmful + 1, scored_until=mark))
        else:
            helpful = min(item.helpful + 1, HELPFUL_CAP)
            items.append(replace(item, helpful=helpful, scored_until=mark))
    return Scored(Playbook(playbook.slug, tuple(items)), unattributed)


def screen_system(
    deltas: Sequence[Delta], evidence: Mapping[str, Evidence]
) -> tuple[tuple[Delta, ...], tuple[Refusal, ...]]:
    """The `scope: system` deltas that may become an issue in the system's repo, and the
    refusals of the rest. A lesson for the system is only ever an `add`: its text passes
    `lesson_refusal` (and carries no comment marker, which would break the issue's block),
    its cited tasks pass the same evidence check a playbook add does, and `keep` rates it.
    Nothing here touches a playbook: the caller files what passes as an issue (ADR-0002)."""
    passed: list[Delta] = []
    refused: list[Refusal] = []
    for delta in deltas:
        why = _system_refusal(delta, evidence)
        if why:
            refused.append(Refusal(delta, why))
        else:
            passed.append(delta)
    return tuple(passed), tuple(refused)


def _system_refusal(delta: Delta, evidence: Mapping[str, Evidence]) -> str | None:
    if delta.op != "add":
        return "a lesson for the system is only proposed as an add"
    if delta.category not in LESSON_CATEGORIES:
        return f"the category {delta.category!r} is not a lesson category"
    if why := lesson_refusal(delta.lesson):
        return why
    if "<!--" in delta.lesson or "-->" in delta.lesson:
        return "the lesson contains a comment marker"
    cited = tuple(dict.fromkeys(delta.tasks))
    checked = _evidence_check(
        delta.slug, delta.category, cited, evidence, delta.lesson, delta.decision
    )
    if checked.why:
        return checked.why
    if not keep(delta.confidence, len(checked.backed), checked.sources):
        return "the lesson is not rated high and appeared in too few tasks to propose"
    return None


def _is_rejected(rejected: Sequence[Rejected], slug: str, category: str, lesson: str) -> bool:
    text = normalise(lesson)
    return any(
        r.slug == slug and r.category == category and normalise(r.lesson) == text for r in rejected
    )


# Words of five characters or more that say nothing about a decision: a lesson that shares
# only these with a decision does not come from it. A closed list, Spanish and English.
_TRIVIAL = frozenset(
    """
    about after again being before could decision decisions every other should still their
    there these those under using where which while would always never lesson task tasks
    antes cuando donde entre estas estos hasta luego nunca otros porque siempre sobre tambien
    tiene tienen todas todos puede pueden tarea tareas leccion decision debe cada
    """.split()
)
_WORD = re.compile(r"[a-z0-9]{5,}")


def shared_term(lesson: str, decision: str) -> bool:
    """Whether `lesson` and `decision` share a non-trivial term: five characters or more,
    accents and case folded, not in the closed `_TRIVIAL` list."""

    def terms(text: str) -> set[str]:
        flat = unicodedata.normalize("NFKD", normalise(text))
        plain = "".join(c for c in flat if not unicodedata.combining(c))
        return {w for w in _WORD.findall(plain) if w not in _TRIVIAL}

    return bool(terms(lesson) & terms(decision))


def _backings(known: Evidence) -> list[Backing]:
    derived = (return_backing(entry, known.task_type) for entry in known.return_history)
    return [*known.backings, *(b for b in derived if b is not None)]


def _decision_refusal(backing: Backing, known: Evidence, lesson: str, cited: int) -> str | None:
    """Why a `human_decision` backing cannot back `lesson`, or `None`: the lesson cites
    that decision, the decision block exists, the role ran in the task and the lesson
    shares a non-trivial term with what was decided."""
    number = int(backing.ref) if backing.ref.isdigit() else 0
    if not cited or cited != number:
        return f"the lesson does not cite Decision {number or '?'}"
    text = known.decisions.get(number)
    if text is None:
        return f"Decision {number} does not exist in the task"
    if backing.slug not in known.ran:
        return f"{backing.slug} did not run in the task"
    if not shared_term(lesson, text):
        return f"the lesson shares no term with Decision {number}"
    return None


@dataclass(frozen=True)
class _Check:
    """The outcome of `_evidence_check`: `why` it refuses (or `None`), the `sources` that
    back the lesson and the cited `backed` tasks, the only ones `keep` may count."""

    why: str | None = None
    sources: frozenset[str] = frozenset()
    backed: tuple[str, ...] = ()


def _evidence_check(
    slug: str,
    category: str,
    tasks: Sequence[str],
    evidence: Mapping[str, Evidence],
    lesson: str = "",
    decision: int = 0,
) -> _Check:
    """Why `tasks` cannot back a lesson of `category` for `slug`, the sources that do back
    it and the tasks that carry one: every task is known and closed, and at least one has a
    `Backing` of that slug and category (a `human_decision` one also needs its decision
    to exist, the role to have run and a term in common with the lesson)."""
    if not tasks:
        return _Check("the delta cites no task")
    for task in tasks:
        known = evidence.get(task)
        if known is None:
            return _Check(f"task {task} has no evidence")
        if not known.closed:
            return _Check(f"task {task} is not closed")
    sources: set[str] = set()
    backed: list[str] = []
    reasons: list[str] = []
    for task in tasks:
        for backing in _backings(evidence[task]):
            if backing.slug != slug or backing.category != category:
                continue
            if backing.source == "human_decision":
                why = _decision_refusal(backing, evidence[task], lesson, decision)
                if why:
                    reasons.append(why)
                    continue
            sources.add(backing.source)
            if task not in backed:
                backed.append(task)
    if not sources:
        return _Check(
            reasons[0]
            if reasons
            else f"no cited task has a return_history entry or a backing of {category} for {slug}"
        )
    return _Check(None, frozenset(sources), tuple(backed))


def _evidence_refusal(
    slug: str, category: str, tasks: Sequence[str], evidence: Mapping[str, Evidence]
) -> str | None:
    """Why `tasks` cannot back a lesson of `category` for `slug`, or `None`."""
    return _evidence_check(slug, category, tasks, evidence).why


def _replace_items(playbook: Playbook, old: Item, new: Item | None) -> Playbook:
    items = tuple(
        new if i.id == old.id and new is not None else i
        for i in playbook.items
        if not (i.id == old.id and new is None)
    )
    return Playbook(playbook.slug, items)
