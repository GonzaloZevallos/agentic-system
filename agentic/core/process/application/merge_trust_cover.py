"""The merge verb's landing-trust cover (landing trust 6b, GH-1245; ADR-0045 addendum GH-1241,
cited).

One `TrustCover` is built per `merge_task` call and never shared: it memoises the gate's answer
per recorded master (so `trust_gate` runs at most once per master per call), keeps the decision
that made `decide` cover a pass, and builds the trust record the merge writes. A product that
does not declare `merge_disjoint` at the upstream tip gets `None` everywhere and costs nothing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from ..domain import merge_trust
from ..domain.task import TaskState
from .merge_trust_gate import TrustDecision, trust_gate
from .ports import Ports


class TrustCover:
    """The gate's decisions of one merge call. `consult` asks the gate, `note_flip` keeps the
    decision that turned an uncovered pass into a covered one, `record` builds the record of
    what the merge did, and `disable` drops everything when a record cannot be built."""

    def __init__(
        self,
        ports: Ports,
        document: TaskState,
        number: int,
        head: str | None,
        master: str,
        touched: tuple[str, ...] | None,
        gains: dict[str, tuple[str, ...] | None],
        clock: Callable[[], datetime],
        log: Callable[[str], None],
    ) -> None:
        self._ports = ports
        self._document = document
        self._number = number
        self._head = head
        self._master = master
        self._touched = touched
        self._gains = gains
        self._clock = clock
        self._log = log
        self._memo: dict[str, TrustDecision | None] = {}
        self._flipped: TrustDecision | None = None
        self._disabled = False

    @property
    def flipped(self) -> bool:
        """Whether a trust decision covered a pass the inert rules would not have."""
        return self._flipped is not None

    def consult(self, recorded: str) -> TrustDecision | None:
        """The gate's decision for the pass recorded on `recorded`, asked once per master;
        None when the product does not declare `merge_disjoint` or the cover is disabled."""
        if self._disabled or self._head is None:
            return None
        if recorded not in self._memo:
            self._memo[recorded] = trust_gate(
                self._ports,
                self._document,
                self._number,
                self._head,
                recorded,
                self._master,
                self._touched,
                self._gains,
                self._clock(),
                self._log,
            )
        return self._memo[recorded]

    def note_flip(self, decision: TrustDecision) -> None:
        """Keeps `decision` as the one `decide` rested on, only when its mode is `trust`."""
        if not self._disabled and decision.mode == "trust":
            self._flipped = decision

    def record(self, ran_checks: bool, ran_fresh: bool) -> merge_trust.TrustRecord | None:
        """The record of this merge: from the flipped decision, else one for a master behind the
        current one, else the same-master read. `skipped` is true exactly when a trust decision
        covered the pass and neither the checks nor a fresh run were made. None without the key.
        A record that cannot be built raises ValueError."""
        if self._disabled or self._head is None:
            return None
        decision = self._flipped or self._behind() or self.consult(self._master)
        if decision is None:
            return None
        skipped = self._flipped is not None and not ran_checks and not ran_fresh
        return merge_trust.merge_record(
            decision.verdict,
            decision.opened,
            skipped,
            decision.green_master,
            self._master,
            self._head,
            self._clock(),
        )

    def disable(self) -> None:
        """Forgets every decision; afterwards the cover answers None and the checks run as
        they would without the key."""
        self._memo.clear()
        self._flipped = None
        self._disabled = True

    def _behind(self) -> TrustDecision | None:
        for recorded, decision in self._memo.items():
            if decision is not None and recorded != self._master:
                return decision
        return None
