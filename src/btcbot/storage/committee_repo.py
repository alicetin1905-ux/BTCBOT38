"""Committee storage: snapshots, AI requests, the spending ledger and decisions.

Snapshots, texts and decisions are written once and never changed. A call is
reserved before it is sent and settled exactly once.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal

from btcbot.contracts.committee import AiCall, CallStatus, CommitteeDecision, MarketSnapshot
from btcbot.core.time import ensure_utc, to_epoch_ms

_NANO = Decimal(1_000_000_000)
#: Questions of the AI trial (D-154) share the budget, but not the limits of the committee.
TRIAL = "trial-"


class BudgetExceededError(RuntimeError):
    """The request could cost more than what is left of the monthly budget."""


def _nano(usd: Decimal) -> int:
    return int((usd * _NANO).to_integral_value(rounding=ROUND_CEILING))


def text_id(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


def month_of(t: datetime) -> str:
    return f"{ensure_utc(t):%Y-%m}"


class CommitteeRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # ------------------------------------------------------------- ledger
    def spent(self, month: str) -> Decimal:
        """Settled cost plus the full reservation of every unsettled call."""
        row = self._conn.execute(
            "SELECT COALESCE(SUM(charged_nusd), 0) FROM ai_calls WHERE month=?", (month,)
        ).fetchone()
        return Decimal(row[0]) / _NANO

    def reserve(self, call: AiCall, texts: Sequence[str], budget: Decimal) -> None:
        """Book the worst-case cost, or raise without booking anything. The check and
        the booking are one transaction, so parallel calls cannot overspend together."""
        if call.status is not CallStatus.RESERVED:
            raise ValueError("only a new call can be reserved")
        if call.text_ids != tuple(text_id(t) for t in texts):
            raise ValueError("text_ids do not match the texts")
        month = month_of(call.started_at)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            left = budget - self.spent(month)
            if call.reserved_usd > left:
                raise BudgetExceededError(
                    f"monthly AI budget: {left:.4f} of {budget} USD left in {month},"
                    f" the next request could cost {call.reserved_usd:.4f}"
                )
            self._conn.executemany(
                "INSERT OR IGNORE INTO ai_texts (text_id, body) VALUES (?,?)",
                zip(call.text_ids, texts, strict=True),
            )
            self._conn.execute(
                "INSERT INTO ai_calls (call_id, decision_id, symbol, started_at_ms, month, status,"
                " charged_nusd, payload) VALUES (?,?,?,?,?,?,?,?)",
                (
                    call.call_id,
                    call.decision_id,
                    call.symbol,
                    to_epoch_ms(call.started_at),
                    month,
                    call.status.value,
                    _nano(call.reserved_usd),
                    call.model_dump_json(),
                ),
            )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def settle(self, call: AiCall) -> None:
        if call.cost_usd is None:
            raise ValueError("a settled call has a cost")
        cur = self._conn.execute(
            "UPDATE ai_calls SET status=?, charged_nusd=?, payload=?"
            " WHERE call_id=? AND status='RESERVED'",
            (call.status.value, _nano(call.cost_usd), call.model_dump_json(), call.call_id),
        )
        if cur.rowcount != 1:
            raise ValueError(f"call {call.call_id} is unknown or already settled")

    # ------------------------------------------------------------- limits
    def trial_spent(self, month: str) -> Decimal:
        """The part of ``spent`` that the AI trial used."""
        row = self._conn.execute(
            "SELECT COALESCE(SUM(charged_nusd), 0) FROM ai_calls"
            " WHERE month=? AND substr(decision_id, 1, ?) = ?",
            (month, len(TRIAL), TRIAL),
        ).fetchone()
        return Decimal(row[0]) / _NANO

    def trial_questions(self, kind: str, now: datetime) -> int:
        """Different questions of this kind of the trial in the UTC day of ``now``."""
        day, prefix = (
            ensure_utc(now).replace(hour=0, minute=0, second=0, microsecond=0),
            TRIAL + kind,
        )
        row = self._conn.execute(
            "SELECT COUNT(DISTINCT decision_id) FROM ai_calls WHERE started_at_ms >= ?"
            " AND started_at_ms < ? AND substr(decision_id, 1, ?) = ?",
            (to_epoch_ms(day), to_epoch_ms(day + timedelta(days=1)), len(prefix), prefix),
        ).fetchone()
        return int(row[0])

    def decisions_with_calls(self, now: datetime) -> int:
        """Decisions that used the AI in the UTC day of ``now``, finished or not."""
        day = ensure_utc(now).replace(hour=0, minute=0, second=0, microsecond=0)
        row = self._conn.execute(
            "SELECT COUNT(DISTINCT decision_id) FROM ai_calls"
            " WHERE started_at_ms >= ? AND started_at_ms < ? AND substr(decision_id, 1, ?) <> ?",
            (to_epoch_ms(day), to_epoch_ms(day + timedelta(days=1)), len(TRIAL), TRIAL),
        ).fetchone()
        return int(row[0])

    def last_call_ms(self, symbol: str) -> int | None:
        """Start of the most recent decision on ``symbol`` that used the AI."""
        row = self._conn.execute(
            "SELECT MIN(started_at_ms) FROM ai_calls WHERE decision_id ="
            " (SELECT decision_id FROM ai_calls WHERE symbol=? AND substr(decision_id, 1, ?) <> ?"
            "  ORDER BY started_at_ms DESC, rowid DESC LIMIT 1)",
            (symbol, len(TRIAL), TRIAL),
        ).fetchone()
        return None if row[0] is None else int(row[0])

    # ------------------------------------------------------------ history
    def save_snapshot(self, s: MarketSnapshot) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO committee_snapshots (snapshot_id, symbol, as_of_ms, payload)"
            " VALUES (?,?,?,?)",
            (s.snapshot_id, s.symbol, to_epoch_ms(s.as_of), s.model_dump_json()),
        )

    def save_decision(self, d: CommitteeDecision, symbol: str, config: str) -> None:
        self._conn.execute(
            "INSERT INTO committee_decisions (decision_id, snapshot_id, symbol, completed_at_ms,"
            " outcome, config, payload) VALUES (?,?,?,?,?,?,?)",
            (
                d.decision_id,
                d.snapshot_id,
                symbol,
                to_epoch_ms(d.completed_at),
                d.outcome.value,
                config,
                d.model_dump_json(),
            ),
        )

    def snapshot(self, snapshot_id: str) -> MarketSnapshot | None:
        row = self._conn.execute(
            "SELECT payload FROM committee_snapshots WHERE snapshot_id=?", (snapshot_id,)
        ).fetchone()
        return None if row is None else MarketSnapshot.model_validate_json(row[0])

    def decision(self, decision_id: str) -> tuple[CommitteeDecision, str] | None:
        """The decision and the committee settings (JSON) it was made with."""
        row = self._conn.execute(
            "SELECT payload, config FROM committee_decisions WHERE decision_id=?", (decision_id,)
        ).fetchone()
        return None if row is None else (CommitteeDecision.model_validate_json(row[0]), row[1])

    def decision_ids(self, limit: int = 20) -> list[str]:
        """Newest first."""
        rows = self._conn.execute(
            "SELECT decision_id FROM committee_decisions"
            " ORDER BY completed_at_ms DESC, rowid DESC LIMIT ?",
            (limit,),
        )
        return [r[0] for r in rows]

    def calls(self, decision_id: str) -> list[AiCall]:
        rows = self._conn.execute(
            "SELECT payload FROM ai_calls WHERE decision_id=? ORDER BY rowid", (decision_id,)
        )
        return [AiCall.model_validate_json(p) for (p,) in rows]

    def text(self, tid: str) -> str | None:
        row = self._conn.execute("SELECT body FROM ai_texts WHERE text_id=?", (tid,)).fetchone()
        return None if row is None else str(row[0])
