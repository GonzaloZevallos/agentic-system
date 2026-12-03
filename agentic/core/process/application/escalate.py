"""An escalation reaches the human through the issue (README.md, 3; ADR-0011): the
`needs-human` label puts the task in the queue, and a comment carries the reason,
after an interview the questions to answer, and how to resume. The state does not
change: it already says why the run stopped. The task pauses right after, in a node
of its own (ADR-0003, addendum), so resuming never tells the human twice.

An escalation by the task cap also breaks the spending down by phase and proposes a
new cap: raising it is the human's call (ADR-0004, 2026-10-05 addendum).

The document is saved once more, from the merged state this node receives. Each branch
of a fan-out saves its own view of it (`finish`), so the last writer loses its sisters'
deliveries until something saves again with the state merged: in the technical stage
that is `integrate`, which hands this node the escalation, and everywhere else it is
this one. A resume from the document must not redo a subtask already delivered."""

from __future__ import annotations

from agentic.shared.configuration import Configuration

from ..domain import document, drawing_answer, escalation_prompts, rate_limit, rules, tracker_items
from ..domain.task import EscalationClass, TaskState
from .ports import Ports
from .run_role import finish

NEEDS_HUMAN = "needs-human"
# How the system's own comments start: a resume looks past them for the human's answer.
ESCALATED = "Escalated: "


async def escalate(state: TaskState, cfg: Configuration, ports: Ports) -> TaskState:
    reason = state.get("escalated")
    if not reason:
        return {}
    # The escalation of any class but a GitHub rate-limit pause ends the invocation: the next
    # limit is a new wait, so the clock is cleared in what is saved and returned (GH-989).
    closed = rate_limit.cleared_on_close(state, {})
    finish(state, closed, ports)
    # The pause the poller retakes writes nothing to the tracker: the document is all there is.
    if not rate_limit.tracker_silent(state):
        if rules.needs_a_human(state):
            ports.tracker.label(state["id"], NEEDS_HUMAN)
        ports.tracker.comment(state["id"], comment(state, cfg, ports))
    return closed


def comment(state: TaskState, cfg: Configuration, ports: Ports) -> str:
    reason = state.get("escalated")
    cls = state.get("escalation_class")
    # The one evaluation of the stall picker: the first line and the block both read it.
    stalled = _session_stalled(state) if cls == "failure" else None
    lines = [f"{ESCALATED}{reason}" + (f" ({stalled})" if stalled else "")]
    questions = state.get("questions_for_human", [])
    number = ports.inbox.issue_of(state["id"])
    if cls is not None:
        usd = rules.suggested_budget(state, cfg.max_budget_usd) if cls == "cap" else None
        lines.extend(_prompt_block(state, cls, number, questions, usd, stalled))
    if questions and cls != "questions":
        lines.append("\nQuestions for you:\n")
        lines.extend(f"{n}. {q}" for n, q in enumerate(questions, 1))
    resume = ""
    if number is not None:
        resume = f"agentic resume --issue {number}"
    if rules.stopped_by_cap(state):
        lines.append("\nSpent by phase:\n")
        lines.extend(
            f"- {phase}: {usd:.2f} USD" for phase, usd in rules.spent_by_phase(state).items()
        )
        lines.append(f"\n{rules.spent_split_line(rules.spent_split(state))}")
        budget = rules.suggested_budget(state, cfg.max_budget_usd)
        resume = f"{resume} --task-budget {budget}" if resume else ""
    lines.append(f"\nTask document: `{document.relative_path(state['id'])}`")
    if resume:
        lines.append(
            f"\nTo resume, answer in comments if there is anything to decide, then run `{resume}`."
        )
    return "\n".join(lines)


def _pending_lines(state: TaskState) -> list[str]:
    """The lines of the typed items still pending (`tracker_human`), in item order."""
    if not rules.tracker_item_pause(state):
        return []
    pending = set(state.get("tracker_human", []))
    return [
        tracker_items.question_line(item)
        for item in tracker_items.human_items(tracker_items.parse(state.get("tracker_items", [])))
        if tracker_items.item_hash(item) in pending
    ]


def _code(command: str) -> str:
    """`command` as inline code, left bare when it carries a backtick of its own."""
    return command if "`" in command else f"`{command}`"


def _drawing_block(state: TaskState, cause: drawing_answer.Cause, number: int | None) -> list[str]:
    """The block of a pause on drawing departures (GH-766): the table's question, recommendation
    and options, then the commands `drawing_answer.prompt_lines` builds for each open number. The
    departures themselves are the escalation's reason; nothing is composed here."""
    question, recommended, options = escalation_prompts.prompt_for("questions", cause)
    fill = {"issue": "<issue>" if number is None else str(number)}
    block = ["", f"Question: {question}", f"Recommended: {_code(recommended.format(**fill))}"]
    block.append("Options:")
    block.extend(f"- {_code(option.format(**fill))}" for option in options)
    if number is not None:
        block.extend(
            f"- {_code(line)}"
            for line in drawing_answer.prompt_lines(state.get("drawing_departures", []), number)
        )
    return block


def _format_cause(state: TaskState) -> escalation_prompts.FormatCause | None:
    """The prompt cause of a format failure (GH-1019): `format_hold` when the task is held,
    `format_refusal` for any other format epoch, `None` for a failure of another kind."""
    if rules.format_held(state):
        return "format_hold"
    return "format_refusal" if rules.format_epoch(state) else None


def _session_stalled(state: TaskState) -> escalation_prompts.StallCause | None:
    """The prompt cause of two stalled attempts in a row (GH-978): `session_stalled` when the
    failures just before the closing escalation say so, `None` otherwise. Never stored."""
    return (
        "session_stalled" if escalation_prompts.stalled_batch(state.get("pause_log", [])) else None
    )


def _prompt_block(
    state: TaskState,
    cls: EscalationClass,
    number: int | None,
    questions: list[str],
    usd: float | None,
    stalled: escalation_prompts.StallCause | None,
) -> list[str]:
    """The one-word block (GH-593): a question, the recommended answer and the options, from
    `escalation_prompts` and closed by the escalation's class and cause. A `returns` escalation of
    a pair whose subtask restarted asks what to change in the brief. For `questions`, the role's
    questions are the question, one per line, and answering them in free text is recommended.
    Presentation only: nothing here decides what happens next."""
    if (drawing_cause := drawing_answer.prompt_cause(state)) is not None:
        return _drawing_block(state, drawing_cause, number)
    pair = rules.returns_pair(state)
    if cls == "returns" and pair is not None and state.get("restarts", {}).get(pair, 0) > 0:
        question, recommended, options = escalation_prompts.restarted_returns_prompt()
    else:
        refusal = state.get("spec_refusal")
        # A refused spec escalates as `classification`: its own cause picks the question.
        cause = refusal["cause"] if cls == "classification" and refusal else None
        # A design direction pause is a `questions` one with a cause of its own, before any other.
        asked: escalation_prompts.PromptCause | None = (
            state.get("design_cause") or cause or state.get("escalation_cause")
        )
        if cls == "failure":
            asked = _format_cause(state) or stalled or asked
        question, recommended, options = escalation_prompts.prompt_for(cls, asked)
    fill = {
        "issue": "<issue>" if number is None else str(number),
        "usd": "<usd>" if usd is None else usd,
    }
    pending = _pending_lines(state)
    shown = list(questions)
    shown.extend(line for line in pending if line not in shown)
    block = [""]
    if cls == "questions" and rules.tracker_item_pause(state):
        question, recommended, options = escalation_prompts.tracker_human_prompt()
        block.append("Question:")
        block.extend(f"{n}. {q}" for n, q in enumerate(shown, 1))
        block.append(question)
    elif cls == "questions" and questions:
        block.append("Question:")
        block.extend(f"{n}. {q}" for n, q in enumerate(questions, 1))
    else:
        block.append(f"Question: {question}")
        # A line `comment` lists under "Questions for you" is not shown a second time.
        unlisted = [line for line in pending if line not in questions]
        if unlisted:
            block.append("Your reply also decides these items:")
            block.extend(f"- {line}" for line in unlisted)
    block.append(f"Recommended: {_code(recommended.format(**fill))}")
    block.append("Options:")
    block.extend(f"- {_code(option.format(**fill))}" for option in options)
    return block
