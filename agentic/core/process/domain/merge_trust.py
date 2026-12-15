"""Whether a pass on a pull request may stand when master's gain since that pass is path-disjoint
from the PR (glossary: Veredicto del delta, ADR-0045 amendment).

Pure: no git, no file, no clock, no env. The paths and shas come from the caller; this module
only decides. `delta_verdict` is the one place the verdict is computed, and every path check
goes through the matcher of the module that owns the list: `master_gain.never_inert`,
`presubmit.fallback_hit` (the stack's `affected_fallback`) and `docs.owned_path` (`docs.paths`).
It defines no path list and no matcher of its own.

It also holds the pure half of the master's health and of the ledger of merges that went in
without master CI: the stored shapes (`MasterHealth`, `TrustRecord`) with their one reader and
one writer each, `ledger` (the culprit set and the unverified-trust count, one walk), `trust_open`
and the two builders of fixed-phrase text (`fix_issue_body`, `relied_on_line`). Nothing here
reads git, a file or the clock: `now` and the commit lists come from the caller.

`rules` is imported only inside the functions that call `rules.same_commit`, never at module
level: `rules` may import this module later, and a module-level edge from here would close a
cycle. `ci` imports `rules`, so `flake_covered` imports `ci` inside the function too."""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal, TypeGuard, get_args

from agentic.core.process.domain import docs, master_gain, presubmit, tracker_refs
from agentic.core.process.domain.instant import parse_instant

if TYPE_CHECKING:
    from agentic.core.process.domain.ci import CiCheck, JobLog

DeltaMode = Literal["trust", "affected", "full"]
DeltaCause = Literal[
    "disjoint",
    "overlap",
    "input_touched",
    "unreadable",
    "not_ancestor",
    "empty_gain",
    "not_declared",
    "stacked",
]

# The mode each cause permits: the one table `DeltaVerdict.mode` reads.
_MODE_OF: Mapping[DeltaCause, DeltaMode] = {
    "disjoint": "trust",
    "overlap": "affected",
    "input_touched": "full",
    "unreadable": "full",
    "not_ancestor": "full",
    "empty_gain": "full",
    "not_declared": "full",
    "stacked": "full",
}


@dataclass(frozen=True)
class DeltaVerdict:
    """What the rule decided, as its `cause`. `mode` is derived from the cause by `_MODE_OF`,
    so a verdict whose mode disagrees with its cause cannot be built. It is the mode the rule
    PERMITS, never what a merge ran: a merge record carries its own field for that."""

    cause: DeltaCause

    @property
    def mode(self) -> DeltaMode:
        return _MODE_OF[self.cause]


def delta_verdict(
    pr_paths: Sequence[str] | None,
    gain_paths: Sequence[str] | None,
    green_master: str,
    current_master: str,
    is_ancestor: bool,
    stacked: bool,
    declared: bool,
    fallback_globs: Sequence[str],
    docs_paths: Sequence[str],
    setup_commands: Sequence[str],
) -> DeltaVerdict:
    """Whether the pass recorded on a head merged with `green_master` may stand now that master
    is at `current_master`, given the paths the PR touches (`pr_paths`) and the paths master
    gained since (`gain_paths`). `None` for either list means it could not be read.

    The first step that holds decides:

    1. not `declared` -> `not_declared`.
    2. `stacked` -> `stacked`, without reading any delta input.
    3. -> `unreadable` when `pr_paths` is None, `gain_paths` is None, `pr_paths` is empty, or a
       PR path normalises outside the repository (starts with `/` or `../`, or is `.` or `..`).
    4. a normalised PR path is the stack file -> `input_touched`.
    5. `green_master` is not an ancestor of `current_master` -> `not_ancestor`.
    6. the shas are equal but the gain is not empty -> `unreadable`.
    7. an empty gain between different shas -> `empty_gain`.
    8. a normalised gain path is never inert (`master_gain.never_inert`), hits a fallback glob
       (`presubmit.fallback_hit`) or is under `docs_paths` (`docs.owned_path`) ->
       `input_touched`.
    9. a normalised gain path is one of the normalised PR paths -> `overlap`.
    10. otherwise -> `disjoint`, which includes equal shas with an empty gain.

    Callers build both path lists from a diff taken without rename detection (`--no-renames`),
    so a rename contributes both its old and its new name; the rule cannot see renames.
    Path-disjoint is not semantic disjointness: the caller decides what it does with `trust`.
    Declared globs are matched as written; only paths are normalised."""
    if not declared:
        return DeltaVerdict("not_declared")
    if stacked:
        return DeltaVerdict("stacked")
    if pr_paths is None or gain_paths is None or not pr_paths:
        return DeltaVerdict("unreadable")
    pr_normal = {_normal(path) for path in pr_paths}
    if any(_outside_repo(path) for path in pr_normal):
        return DeltaVerdict("unreadable")
    if master_gain.STACK_FILE in pr_normal:
        return DeltaVerdict("input_touched")
    if not is_ancestor:
        return DeltaVerdict("not_ancestor")
    if green_master == current_master and gain_paths:
        return DeltaVerdict("unreadable")
    if not gain_paths:
        return (
            DeltaVerdict("disjoint")
            if green_master == current_master
            else DeltaVerdict("empty_gain")
        )
    gain_normal = [_normal(path) for path in gain_paths]
    if any(_voids_trust(path, fallback_globs, docs_paths, setup_commands) for path in gain_normal):
        return DeltaVerdict("input_touched")
    if pr_normal.intersection(gain_normal):
        return DeltaVerdict("overlap")
    return DeltaVerdict("disjoint")


def _normal(path: str) -> str:
    return posixpath.normpath(path)


def _outside_repo(normal: str) -> bool:
    return normal.startswith(("/", "../")) or normal in (".", "..")


def _voids_trust(
    path: str,
    fallback_globs: Sequence[str],
    docs_paths: Sequence[str],
    setup_commands: Sequence[str],
) -> bool:
    return (
        master_gain.never_inert(path, setup_commands)
        or any(presubmit.fallback_hit(glob, path) for glob in fallback_globs)
        or docs.owned_path(docs_paths, path)
    )


HEALTH_MAX_AGE_S = 900
TRUST_UNVERIFIED_MAX = 3
# The most first-parent commits a history read walks; with HEALTH_MAX_AGE_S and
# TRUST_UNVERIFIED_MAX a trusted window is a handful of merges, a longer one reads as full.
LEDGER_COMMITS_MAX = 100

# How long a sha judged flake-covered stays covered without an issue (landing trust 5c): after it
# the red opens its issue like any other, so a cover that is wrong cannot hide a red for long.
MASTER_RED_COVER_S = 3600

TrustCause = Literal["open", "unread", "stale", "red", "unverified_cap"]
HealthState = Literal["green", "red", "pending"]

_DELTA_MODES: tuple[str, ...] = get_args(DeltaMode)
_DELTA_CAUSES: tuple[str, ...] = get_args(DeltaCause)
_TRUST_CAUSES: tuple[str, ...] = get_args(TrustCause)
_SHA = re.compile(r"[0-9a-f]{40}")
_SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_HEX = re.compile(r"[0-9a-f]+")
_PULL_URL = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/pull/[1-9][0-9]*")
_MARKER_PREFIX = "<!-- agentic-master-red: "
_HEALTH_KEYS = frozenset({"last_green", "last_seen", "state", "red_sha"})
_TRUST_KEYS = frozenset(
    {"mode", "verdict", "cause", "open", "open_cause", "green_master", "master", "head", "at"}
)


def _sha_ok(x: object) -> TypeGuard[str]:
    """Exactly 40 lowercase hex characters: the one check of every sha that comes from git or
    goes into an issue body or a marker. Stricter than `rules.full_commit_id` on purpose: the
    body and the marker need 40-hex, and a SHA-256 repository gives `False` here, which the
    callers read as "unread" (so `full`)."""
    return isinstance(x, str) and _SHA.fullmatch(x) is not None


def _slug_ok(x: object) -> TypeGuard[str]:
    """A product name as a slug: the private copy of the shape `notify` checks."""
    return isinstance(x, str) and _SLUG.fullmatch(x) is not None


def _sha_or_none_ok(x: object) -> bool:
    return x is None or _sha_ok(x)


def _delta_mode(x: object) -> TypeGuard[DeltaMode]:
    return isinstance(x, str) and x in _DELTA_MODES


def _delta_cause(x: object) -> TypeGuard[DeltaCause]:
    return isinstance(x, str) and x in _DELTA_CAUSES


def _trust_cause(x: object) -> TypeGuard[TrustCause]:
    return isinstance(x, str) and x in _TRUST_CAUSES


def _utc_text(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat()


@dataclass(frozen=True)
class MasterHealth:
    """What was last read of master's CI: the last green commit (None while none is known),
    when it was read (aware) and the state. `red_sha` is the red commit, set only while red."""

    last_green: str | None
    last_seen: datetime
    state: HealthState
    red_sha: str | None


def parse_master_health(raw: object) -> MasterHealth | None:
    """The one reader of a stored health. Exactly the four keys; any unreadable part -> None.

    `green` needs a valid `last_green` and a null `red_sha`; `red` needs a valid `red_sha` (its
    `last_green` may be null); `pending` needs a null `red_sha`. An unknown state, a short or
    uppercase sha, or an instant without an offset gives None."""
    if not isinstance(raw, Mapping) or set(raw) != _HEALTH_KEYS:
        return None
    last_green, red_sha, state = raw["last_green"], raw["red_sha"], raw["state"]
    last_seen = parse_instant(raw["last_seen"])
    if last_seen is None or not _sha_or_none_ok(last_green) or not _sha_or_none_ok(red_sha):
        return None
    green = last_green if isinstance(last_green, str) else None
    red = red_sha if isinstance(red_sha, str) else None
    if state == "green" and green is not None and red is None:
        return MasterHealth(green, last_seen, "green", None)
    if state == "red" and red is not None:
        return MasterHealth(green, last_seen, "red", red)
    if state == "pending" and red is None:
        return MasterHealth(green, last_seen, "pending", None)
    return None


def health_mapping(health: MasterHealth) -> dict[str, object]:
    """The one writer of a stored health: shas as text or None, the instant as ISO-8601 UTC."""
    return {
        "last_green": health.last_green,
        "last_seen": _utc_text(health.last_seen),
        "state": health.state,
        "red_sha": health.red_sha,
    }


@dataclass(frozen=True)
class TrustRecord:
    """What a merge did about trust, as stored on its task document. `mode` is what the merge
    actually skipped; `verdict` and `cause` are what the rule said, and `open` / `open_cause`
    what `trust_open` said. `green_master`, `master` and `head` are full shas."""

    mode: DeltaMode
    verdict: DeltaMode
    cause: DeltaCause
    open: bool
    open_cause: TrustCause | None
    green_master: str
    master: str
    head: str
    at: datetime

    @property
    def relied(self) -> bool:
        """Whether the merge relied on a past green instead of running CI: the one trust
        predicate. True exactly when `mode == 'trust'`."""
        return self.mode == "trust"


def parse_trust_record(raw: object) -> TrustRecord | None:
    """The one reader of a stored trust record. Exactly its nine keys, literal values, a bool
    `open`, 40-hex shas and an aware `at`; anything else -> None."""
    if not isinstance(raw, Mapping) or set(raw) != _TRUST_KEYS:
        return None
    mode, verdict, cause = raw["mode"], raw["verdict"], raw["cause"]
    opened, open_cause = raw["open"], raw["open_cause"]
    green_master, master, head = raw["green_master"], raw["master"], raw["head"]
    at = parse_instant(raw["at"])
    if (
        at is None
        or not _delta_mode(mode)
        or not _delta_mode(verdict)
        or not _delta_cause(cause)
        or not isinstance(opened, bool)
        or not (open_cause is None or _trust_cause(open_cause))
        or not _sha_ok(green_master)
        or not _sha_ok(master)
        or not _sha_ok(head)
    ):
        return None
    return TrustRecord(
        mode,
        verdict,
        cause,
        opened,
        open_cause if _trust_cause(open_cause) else None,
        green_master,
        master,
        head,
        at,
    )


def trust_mapping(record: TrustRecord) -> dict[str, object]:
    """The one writer of a stored trust record."""
    return {
        "mode": record.mode,
        "verdict": record.verdict,
        "cause": record.cause,
        "open": record.open,
        "open_cause": record.open_cause,
        "green_master": record.green_master,
        "master": record.master,
        "head": record.head,
        "at": _utc_text(record.at),
    }


@dataclass(frozen=True)
class LedgerEntry:
    """What a task document says about one merge: its issue, its pull request (if known), the
    `merge_commit` it recorded (any length) and its `merge_trust` record (if any)."""

    issue: int
    pr: int | None
    merge_commit: str
    trust: TrustRecord | None


@dataclass(frozen=True)
class Culprit:
    """A commit that went onto master after the last green. `issue` and `pr` are None for a
    manual merge (no document) and for an ambiguous commit; `trusted` says the merge skipped
    master CI on a past green."""

    sha: str
    issue: int | None
    pr: int | None
    trusted: bool


@dataclass(frozen=True)
class Ledger:
    """The merges since `last_green`, oldest first, and how many of them relied on trust."""

    last_green: str
    culprits: tuple[Culprit, ...]
    unverified: int


def ledger(
    first_parent: Sequence[str] | None,
    entries: Sequence[LedgerEntry],
    last_green: str | None,
) -> Ledger | None:
    """The culprit set and the unverified-trust count, in one walk; no other counter exists.

    `first_parent` holds exactly the first-parent commits after `last_green`, newest first.
    None when `first_parent` is None, `last_green` is None or not 40-hex, a commit is not
    40-hex, or `last_green` is in the list (it is not an ancestor boundary). An empty list is
    an empty ledger.

    An entry matches a commit when `rules.same_commit(entry.merge_commit, commit)` holds; what
    `same_commit` refuses (too short, not hex) matches nothing. A commit with exactly one
    unambiguous matching entry takes its issue and pr; one with none is a manual merge (None,
    None, not trusted). A commit is ambiguous when two or more entries match it or when its
    entry matches two or more commits: it carries no issue or pr, and counts as trusted if any
    matching entry relied on trust. The ledger errs toward over-counting trusted merges, never
    under-counting them. Culprits come out oldest first."""
    from agentic.core.process.domain import rules

    if first_parent is None or not _sha_ok(last_green):
        return None
    commits = list(first_parent)
    if not all(_sha_ok(commit) for commit in commits) or last_green in commits:
        return None
    matches = [
        [index for index, entry in enumerate(entries) if rules.same_commit(entry.merge_commit, c)]
        for c in commits
    ]
    reach = Counter(index for hits in matches for index in hits)
    culprits: list[Culprit] = []
    unverified = 0
    for commit, hits in zip(reversed(commits), reversed(matches), strict=True):
        relied = any(_relied(entries[index]) for index in hits)
        if len(hits) == 1 and reach[hits[0]] == 1:
            entry = entries[hits[0]]
            culprit = Culprit(commit, entry.issue, entry.pr, relied)
        else:
            culprit = Culprit(commit, None, None, relied)
        culprits.append(culprit)
        unverified += culprit.trusted
    return Ledger(last_green, tuple(culprits), unverified)


def _relied(entry: LedgerEntry) -> bool:
    return entry.trust is not None and entry.trust.relied


def trust_open(
    health: MasterHealth | None, now: datetime, ledger: Ledger | None
) -> tuple[bool, TrustCause]:
    """Whether a merge may rely on trust now, and the cause. `now` must be aware (ValueError).

    The first step that holds decides:

    1. `unread`: health is None, its `last_green` is None, the ledger is None or was built for
       another `last_green`.
    2. `stale`: the health is older than `HEALTH_MAX_AGE_S` (exactly that is fine) or from the
       future.
    3. `red`: the state is red.
    4. `unverified_cap`: `ledger.unverified >= TRUST_UNVERIFIED_MAX`.
    5. `open` (a fresh `pending` reaches it).

    Only `open` is True."""
    from agentic.core.process.domain import rules

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be an aware datetime")
    if (
        health is None
        or health.last_green is None
        or ledger is None
        or not rules.same_commit(ledger.last_green, health.last_green)
    ):
        return False, "unread"
    age = (now - health.last_seen).total_seconds()
    if age > HEALTH_MAX_AGE_S or age < 0:
        return False, "stale"
    if health.state == "red":
        return False, "red"
    if ledger.unverified >= TRUST_UNVERIFIED_MAX:
        return False, "unverified_cap"
    return True, "open"


def master_red_marker(product: str, red_sha: str) -> str:
    """The one writer of the master-red marker. ValueError unless `product` is a slug and
    `red_sha` is 40-hex."""
    if not _slug_ok(product) or not _sha_ok(red_sha):
        raise ValueError("the marker needs a product slug and a 40-hex sha")
    return f"{_MARKER_PREFIX}{product} {red_sha} -->"


def marker_matches(body: str, product: str, red_sha: str) -> bool:
    """The one matcher of the marker: whether the last non-empty line of `body` is exactly the
    marker of `product` and `red_sha`. A copy anywhere else in the body does not match."""
    if not _slug_ok(product) or not _sha_ok(red_sha):
        return False
    return _last_line(body) == master_red_marker(product, red_sha)


def _last_line(body: str) -> str | None:
    """The last line of `body` that is not blank, without its trailing `\\r`; None if none is."""
    lines = [line.rstrip("\r") for line in body.split("\n") if line.strip()]
    return lines[-1] if lines else None


def master_red_open(body: str, product: str) -> bool:
    """Whether `body` is the body of an open master-red issue of `product`: its last non-empty
    line (the rule of `marker_matches`) is the marker of `product` with any 40-hex sha."""
    if not _slug_ok(product):
        return False
    pattern = re.escape(_MARKER_PREFIX) + re.escape(product) + " [0-9a-f]{40}" + re.escape(" -->")
    last = _last_line(body)
    return last is not None and re.fullmatch(pattern, last) is not None


def cover_in_force(covered_at: datetime, now: datetime) -> bool:
    """Whether a cover given at `covered_at` still holds at `now`: for `MASTER_RED_COVER_S`
    seconds, and never when the clock went back before it was given."""
    return 0 <= (now - covered_at).total_seconds() < MASTER_RED_COVER_S


def flake_covered(
    *,
    red: Sequence[CiCheck],
    logs: Sequence[JobLog],
    blocks: Mapping[str, Mapping[str, Sequence[str]]],
    forms: Mapping[str, presubmit.RerunForm],
) -> bool:
    """Whether a red master is explained by declared flakes alone (landing trust 5c), the one
    decision of it. `red` is the red current runs of the declared names, `logs` the failed-job
    logs of the red sha, `blocks` the job -> check -> ids of each job's `agentic-flakes:` block
    and `forms` the `rerun_checks` read at the last green sha. Covered only when `red` is not
    empty and every red run has: exactly one log of its job, read whole; a FAILURE conclusion; one
    failed step and no ERROR id line; a non-empty, complete id set (the union of what the `test_id`
    of each check its job's block names finds) with every id in that same job's block. Anything
    else, an unread, cut or missing log included, is not covered."""
    if not red:
        return False
    return all(_run_covered(run, logs, blocks.get(run.name, {}), forms) for run in red)


def _run_covered(
    run: CiCheck,
    logs: Sequence[JobLog],
    block: Mapping[str, Sequence[str]],
    forms: Mapping[str, presubmit.RerunForm],
) -> bool:
    from agentic.core.process.domain import ci

    mine = [log for log in logs if log.job == run.name and log.link == run.link]
    if len(mine) != 1 or run.conclusion != "FAILURE":
        return False
    log = mine[0]
    if log.cause != "read" or log.truncated_bytes > 0 or not log.text:
        return False
    steps = ci.failed_steps(log.text)
    if len(steps) != 1 or ci.UNKNOWN_STEP in steps:
        return False
    if ci.error_ids(log.text):
        return False
    clean = ci.log_text(log.text)
    found: set[str] = set()
    for check in block:
        form = forms.get(check)
        if form is None:
            continue
        ids = presubmit.failed_ids(clean, form.test_id)
        if not presubmit.ids_complete(clean, ids):
            return False
        found.update(ids)
    allowed = {item for ids in block.values() for item in ids}
    return bool(found) and found <= allowed


def _number_ok(x: object) -> bool:
    return x is None or (isinstance(x, int) and not isinstance(x, bool))


def fix_issue_body(ledger: Ledger | None, health: MasterHealth, product: str) -> str | None:
    """The body of the issue that asks for master to be fixed, or None unless `health` is red
    with a valid `red_sha`, `product` is a slug and every sha and number of the ledger is
    valid.

    Built only from fixed English phrases, validated shas (`red_sha`, `ledger.last_green`, each
    culprit), integers (the issue and pr numbers, the unverified count) and one fixed word per
    culprit. No commit subject, document field or other third-party text ever goes in. The last
    line is the marker.

    With a ledger, the last green is `ledger.last_green` and the culprits are listed. With
    `ledger` None the merges were not read: the last green is `health.last_green` when it is a
    valid sha (else the word `unknown`), the culprit section is the phrase "Merges since the
    last green: unread." and there is no count of merges relying on trust."""
    red_sha = health.red_sha
    if health.state != "red" or not _sha_ok(red_sha) or not _slug_ok(product):
        return None
    if ledger is None:
        green = health.last_green if _sha_ok(health.last_green) else "unknown"
        return "\n".join(
            [
                f"Master is red at {red_sha}.",
                f"Last green master: {green}.",
                "",
                "Merges since the last green: unread.",
                "",
                master_red_marker(product, red_sha),
            ]
        )
    if not _sha_ok(ledger.last_green) or not isinstance(ledger.unverified, int):
        return None
    for culprit in ledger.culprits:
        if not _sha_ok(culprit.sha) or not _number_ok(culprit.issue) or not _number_ok(culprit.pr):
            return None
    lines = [
        f"Master is red at {red_sha}.",
        f"Last green master: {ledger.last_green}.",
        f"Merges relying on trust since then: {ledger.unverified}.",
        "",
        "Merges since the last green, oldest first:",
    ]
    lines += [_culprit_line(culprit) for culprit in ledger.culprits] or ["- none"]
    lines += ["", master_red_marker(product, red_sha)]
    return "\n".join(lines)


def _culprit_line(culprit: Culprit) -> str:
    parts = [f"- {culprit.sha}"]
    if culprit.issue is not None:
        parts.append(f"issue #{culprit.issue}")
    if culprit.pr is not None:
        parts.append(f"PR #{culprit.pr}")
    word = "trusted" if culprit.trusted else ("manual" if culprit.issue is None else "checked")
    return " ".join(parts) + f" ({word})"


def ledger_entries(
    documents: Iterable[tuple[int, Mapping[str, object]]],
) -> tuple[LedgerEntry, ...]:
    """One entry per task document that recorded a merge commit, in the order given.

    `documents` are pairs of an issue number and the document's frontmatter. A document is
    skipped unless its issue is a positive int and its `merge_commit` is a non-empty lowercase
    hex string; `ledger` then shows that commit as a manual merge, so a skip never drops one.
    `pr` is the pull request number when `pull_request` is a GitHub pull request URL, else
    None; `trust` is the parsed `merge_trust` record, None when absent or unreadable."""
    entries: list[LedgerEntry] = []
    for issue, raw in documents:
        if isinstance(issue, bool) or not isinstance(issue, int) or issue <= 0:
            continue
        commit = raw.get("merge_commit")
        if not isinstance(commit, str) or _HEX.fullmatch(commit) is None:
            continue
        entries.append(
            LedgerEntry(
                issue,
                _pull_number(raw.get("pull_request")),
                commit,
                parse_trust_record(raw.get("merge_trust")),
            )
        )
    return tuple(entries)


def _pull_number(value: object) -> int | None:
    if not isinstance(value, str) or _PULL_URL.fullmatch(value) is None:
        return None
    try:
        return tracker_refs.pull_request_number(value)
    except ValueError:
        return None


def effective_mode(verdict: DeltaVerdict, opened: tuple[bool, TrustCause] | None) -> DeltaMode:
    """The one place the effective trust mode is computed: `trust` only when the rule permits it
    and `trust_open` said open; anything else, including no opening read, is `full`."""
    return "trust" if verdict.mode == "trust" and opened == (True, "open") else "full"


def merge_record(
    verdict: DeltaVerdict,
    opened: tuple[bool, TrustCause] | None,
    skipped: bool,
    green_master: str,
    master: str,
    head: str,
    at: datetime,
) -> TrustRecord:
    """The one constructor of a trust record; storage stays with `trust_mapping`. `mode` is
    `trust` iff the merge skipped CI. Skipping needs the effective mode to be `trust`; a record
    with a short or uppercase sha is refused: ValueError."""
    if skipped and effective_mode(verdict, opened) != "trust":
        raise ValueError("a merge may skip CI only when the verdict and the opening both trust")
    if not (_sha_ok(green_master) and _sha_ok(master) and _sha_ok(head)):
        raise ValueError("a trust record needs 40-hex shas")
    open_ok, open_cause = opened if opened is not None else (False, None)
    return TrustRecord(
        "trust" if skipped else "full",
        verdict.mode,
        verdict.cause,
        open_ok,
        open_cause,
        green_master,
        master,
        head,
        at,
    )


def unclosed_trust(frontmatter: Mapping[str, object]) -> Literal["held", "read"] | None:
    """Whether a document relied on trust yet never recorded its merge commit: `held` when it
    says it was auto-merged, `read` when only its auto-merge head can tell (the caller reads
    the pull request), None when it is closed or not a trust merge."""
    record = parse_trust_record(frontmatter.get("merge_trust"))
    if record is None or not record.relied:
        return None
    commit = frontmatter.get("merge_commit")
    if isinstance(commit, str) and commit != "":
        return None
    merged_at = frontmatter.get("auto_merged_at")
    if isinstance(merged_at, str) and merged_at != "":
        return "held"
    head = frontmatter.get("auto_merge_head")
    if isinstance(head, str) and head != "":
        return "read"
    return None


def relied_on_line(record: TrustRecord) -> str | None:
    """The merge comment's "CI relied on" line, built only from the record: None unless it
    relied on trust and its three shas are valid. One fixed phrase around three shas."""
    if not record.relied:
        return None
    if not (_sha_ok(record.green_master) and _sha_ok(record.master) and _sha_ok(record.head)):
        return None
    return (
        f"CI relied on: green master {record.green_master}, master {record.master},"
        f" head {record.head}."
    )
