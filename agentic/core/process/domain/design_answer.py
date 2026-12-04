"""The design question record (GH-1357): asking, answering and the ladder predicates. Pure.

The only composer of patches on `state["design_questions"]`: no other module writes that key.
The ladder (`rules._design_ladder`) and the `design_question` node read the record only through
the predicates here. `closed_choice` and `closed_block` read the closed ones for UI Designer's
check and for the block its input carries; `token` is the only builder of the `Design <n>` string
and `answer_tokens` gives the tokens a cite may name; `cite_refusal` and `cite_check` check a UI
Lead item's cite of the design direction (GH-1354). `answers` is the parser of the owner's
comments: the only reader of the `Design <n>: <letter>` grammar, it produces the `Reading` of each
number that `answer_patch` takes; every line it reads comes through `comment_lines.plain_lines`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Final, Literal, Protocol

from .comment_lines import plain_lines
from .refusal import OutputRefusal
from .refusal_retry import clean_detail, clean_value
from .roles import UI_DESIGNER
from .schemas import DesignQuestion, UiDesignItem
from .task import (
    DesignAnswerRecord,
    DesignOption,
    DesignQuestionRecord,
    DesignQuestionTombstone,
    Letter,
    TaskState,
)

Reading = Letter | Literal["owner_rule", "malformed"]
"""What the owner's comments say of one question number: a letter, the owner's rule closing it, or
a reply that is malformed. `answers` produces one per number."""


_ANSWER = re.compile(r"^\s*Design ([1-9][0-9]{0,5}): ([A-C])\s*$")
_SHAPED = re.compile(r"^\s*(?i:Design)\s*([0-9]+)")
_DIGITS_MAX = 6
_LETTERS: Final[Mapping[str, Letter]] = {"A": "A", "B": "B", "C": "C"}

CLOSED_HEADER = "Closed design questions (do not ask them again):"

_Entry = DesignQuestionRecord | DesignQuestionTombstone


def _entries(state: TaskState) -> list[_Entry]:
    return state.get("design_questions", [])


def _records(state: TaskState) -> list[DesignQuestionRecord]:
    return [q for q in _entries(state) if "unreadable" not in q]


def ask_patch(
    state: TaskState,
    choice: str,
    options: list[DesignOption],
    recommended: Letter,
    commit: str | None,
) -> dict[str, list[_Entry]] | None:
    """The patch that appends a new question, numbered one above the largest number ever used
    (a tombstone counts, so a number is never reused); `None` when an open question with the same
    `choice` and `asked_commit` is already there. An answered one does not block a new one."""
    entries = _entries(state)
    for q in _records(state):
        if "answer" not in q and q["choice"] == choice and q["asked_commit"] == commit:
            return None
    number = 1 + max((q["number"] for q in entries), default=0)
    question: DesignQuestionRecord = {
        "number": number,
        "choice": choice,
        "options": options,
        "recommended": recommended,
        "asked_commit": commit,
    }
    return {"design_questions": [*entries, question]}


def _answered(q: DesignQuestionRecord, reading: Reading, at_runs: int) -> DesignQuestionRecord:
    """`q` after `reading`, which is not yet an answer, folded in."""
    if reading == "owner_rule":
        answer: DesignAnswerRecord = {
            "letter": None,
            "text": None,
            "closed_by": "owner_rule",
            "runs": at_runs,
        }
    elif reading != "malformed" and (
        offered := next((o for o in q["options"] if o["letter"] == reading), None)
    ):
        answer = {
            "letter": offered["letter"],
            "text": offered["text"],
            "closed_by": "letter",
            "runs": at_runs,
        }
    else:
        return {**q, "malformed": True}
    return {
        "number": q["number"],
        "choice": q["choice"],
        "options": q["options"],
        "recommended": q["recommended"],
        "asked_commit": q["asked_commit"],
        "answer": answer,
    }


def answer_patch(
    state: TaskState, readings: Mapping[int, Reading], at_runs: int
) -> dict[str, list[_Entry]] | None:
    """The patch that writes what the owner said into each open question `readings` names, with
    `at_runs` the runs the state held. A letter the question did not offer, or a malformed reading,
    only marks it malformed. An answer is final once written, a tombstone is never touched and an
    unknown number is ignored. `None` when nothing changes."""
    entries = _entries(state)
    out: list[_Entry] = []
    for q in entries:
        if "unreadable" in q or "answer" in q or q["number"] not in readings:
            out.append(q)
        else:
            out.append(_answered(q, readings[q["number"]], at_runs))
    return {"design_questions": out} if out != entries else None


def _norm(choice: str) -> str:
    return " ".join(choice.casefold().split())


def closed_choice(state: TaskState, question: DesignQuestion) -> int | None:
    """The number of an answered question (by letter or by the owner's rule) whose `choice` equals
    the draft's after `casefold()` and whitespace collapse; `None` when there is none. The commit
    is not compared: a closed choice stays closed at any commit. A paraphrase is not caught: the
    real guard is the closed block of UI Designer's input and its prompt, this only catches the
    literal repeat."""
    wanted = _norm(question.choice)
    return next(
        (q["number"] for q in _records(state) if "answer" in q and _norm(q["choice"]) == wanted),
        None,
    )


def token(number: int) -> str:
    """The `Design <n>` string of question `number`: the only builder of it. The owner answers
    with it, the closed block shows it after `cite as:` and a cite may name it."""
    return f"Design {number}"


def _closed(state: TaskState) -> list[tuple[str, str]]:
    """The one walk `closed_block` and `answer_tokens` share: for each closed question, in
    order, its token and its line of the block, naming the choice literal and how it closed (the
    letter with its option text, or the owner's rule)."""
    out: list[tuple[str, str]] = []
    for q in _records(state):
        answer = q.get("answer")
        if answer is None:
            continue
        if answer["closed_by"] == "owner_rule":
            how = "closed by an owner's rule, see the Human section"
        else:
            how = f"{answer['letter']}, {answer['text']}"
        name = token(q["number"])
        out.append((name, f"{name} - {q['choice']}: {how} (cite as: {name})"))
    return out


def closed_block(state: TaskState) -> str:
    """The block UI Designer's and UI Lead's input carries for the closed questions: `""` when
    none is closed, else a header and one line per closed question, naming the choice literal and
    how it closed, and ending in the token a cite of it names (`(cite as: Design <n>)`)."""
    lines = [line for _, line in _closed(state)]
    return "\n".join([CLOSED_HEADER, *lines]) if lines else ""


def answer_tokens(state: TaskState) -> frozenset[str]:
    """One token per closed question, one closed by the owner's rule included. Pure: reads only
    `design_questions`, and no `design_answers` key exists."""
    return frozenset(name for name, _ in _closed(state))


def open_question(state: TaskState) -> DesignQuestionRecord | None:
    """The first question with no answer, or `None`."""
    return next((q for q in _records(state) if "answer" not in q), None)


def _latest_answer(state: TaskState) -> DesignAnswerRecord | None:
    return next((a for q in reversed(_records(state)) if (a := q.get("answer"))), None)


def runs_mark(state: TaskState) -> int:
    """The runs coordinate: how many runs the state holds. The one place that computes it. The
    design gate records it as `design_direction.runs` and the answer patch must take it as
    `at_runs`, so an answer and a reading are always compared on the same scale."""
    return len(state.get("runs", []))


def reread_due(state: TaskState) -> bool:
    """Whether the latest answer came after the design direction was last read: its `runs` is above
    the direction's (absent reads 0). `False` when no question is answered.

    The strict `>` holds: a question is written only by a UI Designer run that lands, a landed run
    grows `runs`, a run that fails never enters `runs`, and the gate runs no role. So an answer
    whose mark equals `design_direction.runs`, with no run in between, cannot happen."""
    answer = _latest_answer(state)
    return answer is not None and answer["runs"] > state.get("design_direction", {}).get("runs", 0)


def reread_unsettled(state: TaskState) -> bool:
    """Whether a question is answered and the direction last read is neither unread nor `ready`:
    the reread found it wanting, so the gate stays due until it reads `ready`. An absent or empty
    direction is not unsettled."""
    if _latest_answer(state) is None:
        return False
    return state.get("design_direction", {}).get("state") not in (None, "ready")


def rerun_due(state: TaskState) -> bool:
    """Whether the latest answer came after the latest UI Designer run: its `runs` is above that
    run's index in `state["runs"]` (-1 when there is none). `False` when none is answered."""
    answer = _latest_answer(state)
    if answer is None:
        return False
    runs = state.get("runs", [])
    last = max(
        (i for i, r in enumerate(runs) if r.get("section", r["role"]) == UI_DESIGNER.name),
        default=-1,
    )
    return answer["runs"] > last


def answers(
    comments: Sequence[str],
    offered: Mapping[int, Collection[Letter]],
    owner_rule_marked: Collection[int],
) -> Mapping[int, Reading]:
    """What the owner's `comments` say of each question number in `offered`, the letters each
    question offered. The grammar is a whole line `Design <n>: <letter>` (`_ANSWER`, case
    sensitive); every other line starting `Design <digit>` in any case (`_SHAPED`) is a reading
    too, `malformed`, never prose. A number not in `offered` is absent, whatever the lines say.

    `comments` are the owner-authored bodies, in order, posted after the oldest question in
    `offered` was asked. A line naming a number before its question existed is the caller's to
    exclude, which is safe because numbers are never reused. Fenced and quoted lines are ignored.

    In one comment a number whose lines all give the same letter reads that letter; two letters,
    or any malformed line, read `malformed`. Across comments the later reading replaces the
    earlier: a clean letter repairs a malformed one and a malformed line replaces a letter.

    `owner_rule_marked` holds the numbers the owner's rule closes, filtered by time per number by
    the caller, while letter lines are not. A number in it that no `Design <n>` line of any
    comment names reads `owner_rule`; if a line names it, its reading stands, whatever the
    comment order."""
    out: dict[int, Reading] = {}
    for text in comments:
        seen: dict[int, set[Reading]] = {}
        for line in plain_lines(text):
            valid = _ANSWER.match(line)
            if valid:
                number = int(valid.group(1))
                if number in offered:
                    letter = _LETTERS[valid.group(2)]
                    seen.setdefault(number, set()).add(
                        letter if letter in offered[number] else "malformed"
                    )
                continue
            shaped = _SHAPED.match(line)
            if shaped and len(shaped.group(1)) <= _DIGITS_MAX and int(shaped.group(1)) in offered:
                seen.setdefault(int(shaped.group(1)), set()).add("malformed")
        for number, readings in seen.items():
            out[number] = next(iter(readings)) if len(readings) == 1 else "malformed"
    for number in owner_rule_marked:
        if number in offered and number not in out:
            out[number] = "owner_rule"
    return out


def stray_numbers(comments: Sequence[str], open_numbers: Collection[int]) -> list[tuple[int, str]]:
    """Each number a `Design <n>` line names that is not in `open_numbers`, with the comment that
    holds the line, in order and without repeats of the same pair. A line counts as `answers`
    counts it: a whole `Design <n>: <letter>` (`_ANSWER`) or any shaped one (`_SHAPED`) read through
    `plain_lines`, so a fenced or quoted line names nothing. Pure: the caller decides what an
    unknown number costs (resume refuses it, as it does an unknown drawing departure)."""
    out: list[tuple[int, str]] = []
    for text in comments:
        for line in plain_lines(text):
            hit = _ANSWER.match(line) or _SHAPED.match(line)
            if hit is None or len(hit.group(1)) > _DIGITS_MAX:
                continue
            number = int(hit.group(1))
            if number not in open_numbers and (number, text) not in out:
                out.append((number, text))
    return out


# -- the cite of the design direction (GH-1354) -----------------------------------------------

Cited = Callable[[str | None, str, Collection[str]], bool]
"""Whether a cite is a line of the direction text or one of the tokens: Knowledge's rule, which
Process reaches only through `DesignDirectionJudge.cited`."""


class _CiteJudge(Protocol):
    def cited(self, text: str | None, line: str, tokens: Collection[str]) -> bool: ...


def _direction_indices(items: Sequence[UiDesignItem]) -> list[int]:
    return [
        i
        for i, item in enumerate(items)
        if item.kind == "blocking" and item.criterion == "direction"
    ]


def _cite_refusal(index: int, detail: str, cites: str) -> OutputRefusal:
    return OutputRefusal(
        "direction_cite",
        f"items[{index}].cites",
        clean_detail(detail),
        value=clean_value(cites),
    )


def cite_refusal(
    items: Sequence[UiDesignItem],
    text: str | None,
    tokens: Collection[str],
    cited: Cited,
) -> OutputRefusal | None:
    """The `direction_cite` refusal of the first blocking item with `criterion: direction` whose
    `cites` is empty or that `cited` rejects against `text` and `tokens`; `None` when none is.
    An observation, and an item with `criterion: other`, pass with an empty `cites`. With no
    direction text and no tokens nothing can be cited, so the first such item is refused with the
    way out. Pure: `cited` is the caller's, and nothing is read or written here."""
    for i in _direction_indices(items):
        cites = items[i].cites
        if text is None and not tokens:
            return _cite_refusal(
                i,
                "no direction text and no picks to cite: mark the item `criterion: other`",
                cites,
            )
        if not cites.strip():
            return _cite_refusal(
                i,
                "the item has `criterion: direction` but cites nothing: name the line of the "
                "design direction or the token after `cite as:`",
                cites,
            )
        if not cited(text, cites, tokens):
            return _cite_refusal(
                i,
                f"`{clean_value(cites)}` is neither a line of the design direction nor a token "
                "after `cite as:`",
                cites,
            )
    return None


def cite_check(
    state: TaskState, judge: _CiteJudge | None, text: str | None
) -> Callable[[Sequence[UiDesignItem]], OutputRefusal | None]:
    """The check of a UI Lead's items that a node builds once its state, judge and direction text
    are known: `cite_refusal` with the tokens of `answer_tokens(state)` and `judge.cited`. It
    fails closed: with no judge, any blocking `criterion: direction` item is refused, since its
    cite cannot be checked."""
    tokens = answer_tokens(state)

    def check(items: Sequence[UiDesignItem]) -> OutputRefusal | None:
        if judge is None:
            for i in _direction_indices(items):
                return _cite_refusal(i, "the direction cannot be checked", items[i].cites)
            return None
        return cite_refusal(items, text, tokens, judge.cited)

    return check
