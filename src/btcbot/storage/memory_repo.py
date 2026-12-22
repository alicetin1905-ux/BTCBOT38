"""Decisions, outcomes and supervisor reviews. Append-only.

Outcomes are only handed out with a moment: the caller says what time it is, and gets what
was known by then.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from btcbot.contracts.memory import Alternative, DecisionRecord, Outcome
from btcbot.contracts.supervision import SupervisorReview
from btcbot.core.time import to_epoch_ms

ACCOUNT = "ACCOUNT"


class MemoryRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn

    # ------------------------------------------------------------ decisions
    def remember(self, r: DecisionRecord) -> bool:
        """False if this decision is stored already. Another content for it is refused."""
        known = self.about(r.source, r.subject)
        if known is not None:
            if known.record_id != r.record_id:
                raise ValueError(f"{r.subject} is remembered with other information")
            return False
        self._c.execute(
            "INSERT INTO decision_records VALUES (?,?,?,?,?,?,?,?)",
            (
                r.record_id,
                r.source,
                r.subject,
                r.kind.value,
                r.symbol,
                r.strategy_id,
                to_epoch_ms(r.as_of),
                r.model_dump_json(),
            ),
        )
        return True

    def knows(self, source: str, subject: str) -> bool:
        row = self._c.execute(
            "SELECT 1 FROM decision_records WHERE source=? AND subject=?", (source, subject)
        ).fetchone()
        return row is not None

    def about(self, source: str, subject: str) -> DecisionRecord | None:
        row = self._c.execute(
            "SELECT payload FROM decision_records WHERE source=? AND subject=?", (source, subject)
        ).fetchone()
        return DecisionRecord.model_validate_json(row[0]) if row else None

    def record(self, record_id: str) -> DecisionRecord | None:
        row = self._c.execute(
            "SELECT payload FROM decision_records WHERE record_id=?", (record_id,)
        ).fetchone()
        return DecisionRecord.model_validate_json(row[0]) if row else None

    def records(self, before: datetime, strategy_id: str | None = None) -> list[DecisionRecord]:
        """Decisions made before this moment, oldest first."""
        rows = self._c.execute(
            "SELECT payload FROM decision_records WHERE as_of_ms<? AND (? IS NULL OR strategy_id=?)"
            " ORDER BY as_of_ms, record_id",
            (to_epoch_ms(before), strategy_id, strategy_id),
        )
        return [DecisionRecord.model_validate_json(r[0]) for r in rows]

    # ------------------------------------------------------------- outcomes
    def add_outcome(self, o: Outcome) -> bool:
        """False if it is stored already. A different result for it is refused."""
        basis = o.alternative.value if o.alternative else ACCOUNT
        row = self._c.execute(
            "SELECT payload FROM decision_outcomes WHERE record_id=? AND basis=?",
            (o.record_id, basis),
        ).fetchone()
        if row is not None:
            if Outcome.model_validate_json(row[0]) != o:
                raise ValueError(f"{basis} of {o.record_id} is stored with another result")
            return False
        r = self.record(o.record_id)
        if r is None:
            raise ValueError("an outcome belongs to a remembered decision")
        if o.known_at <= r.as_of:
            raise ValueError("an outcome cannot be known at the decision")
        self._c.execute(
            "INSERT INTO decision_outcomes VALUES (?,?,?,?)",
            (o.record_id, basis, to_epoch_ms(o.known_at), o.model_dump_json()),
        )
        return True

    def outcomes(self, known_by: datetime, alternative: Alternative | None) -> dict[str, Outcome]:
        """By record id: only what was known at ``known_by``. None = the account itself."""
        rows = self._c.execute(
            "SELECT payload FROM decision_outcomes WHERE basis=? AND known_at_ms<=?",
            (alternative.value if alternative else ACCOUNT, to_epoch_ms(known_by)),
        )
        found = (Outcome.model_validate_json(r[0]) for r in rows)
        return {o.record_id: o for o in found}

    def has(self, record_id: str) -> set[str]:
        """Which outcomes are stored for a decision."""
        rows = self._c.execute(
            "SELECT basis FROM decision_outcomes WHERE record_id=?", (record_id,)
        )
        return {r[0] for r in rows}

    # -------------------------------------------------------------- reviews
    def add_review(self, r: SupervisorReview) -> None:
        self._c.execute(
            "INSERT INTO supervisor_reviews VALUES (?,?,?,?,?)",
            (
                r.review_id,
                r.proposal_id,
                r.verdict.value,
                to_epoch_ms(r.completed_at),
                r.model_dump_json(),
            ),
        )

    def review(self, proposal_id: str) -> SupervisorReview | None:
        row = self._c.execute(
            "SELECT payload FROM supervisor_reviews WHERE proposal_id=?", (proposal_id,)
        ).fetchone()
        return SupervisorReview.model_validate_json(row[0]) if row else None
