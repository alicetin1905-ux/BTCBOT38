"""The last known state of the running system, its history, and the period reports."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from btcbot.contracts.operations import (
    CandidateOutcome,
    CandidateStage,
    CoinScan,
    Heartbeat,
    MarketSample,
    PeriodKind,
    PeriodReport,
    SystemHealth,
)
from btcbot.core.time import from_epoch_ms, to_epoch_ms

TICKER, MICRO, VIEW, BEAT = "ticker", "microstructure", "coin", "heartbeat:"
LIQUIDATIONS, AGREEMENT = "liquidations", "liquidations check"
PLAN = "ai plan"


class LiveRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn

    @contextmanager
    def together(self) -> Iterator[None]:
        """Several writes as one: a reader sees all of them or none."""
        self._c.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._c.execute("ROLLBACK")
            raise
        self._c.execute("COMMIT")

    # --------------------------------------------------------------- latest
    def put(self, component: str, symbol: str, at: datetime, payload: str) -> None:
        """Newer replaces older; an older one is ignored."""
        self._c.execute(
            "INSERT INTO latest_views VALUES (?,?,?,?) ON CONFLICT (component, symbol) DO UPDATE"
            " SET at_ms=excluded.at_ms, payload=excluded.payload"
            " WHERE excluded.at_ms >= latest_views.at_ms",
            (component, symbol, to_epoch_ms(at), payload),
        )

    def latest(self, component: str) -> dict[str, tuple[datetime, Any]]:
        rows = self._c.execute(
            "SELECT symbol, at_ms, payload FROM latest_views WHERE component=?", (component,)
        )
        return {r[0]: (from_epoch_ms(r[1]), json.loads(r[2])) for r in rows}

    def beat(self, h: Heartbeat) -> None:
        self.put(BEAT + h.component, "", h.at, h.model_dump_json())

    def beats(self) -> dict[str, Heartbeat]:
        rows = self._c.execute(
            "SELECT payload FROM latest_views WHERE substr(component, 1, ?)=?", (len(BEAT), BEAT)
        )
        found = [Heartbeat.model_validate_json(r[0]) for r in rows]
        return {h.component: h for h in found}

    # -------------------------------------------------------------- history
    def add_samples(self, samples: Sequence[MarketSample]) -> int:
        """The first measurement of a minute stays."""
        before = self._c.total_changes
        self._c.executemany(
            "INSERT OR IGNORE INTO market_samples VALUES (?,?,?)",
            [(s.symbol, to_epoch_ms(s.at), s.model_dump_json(exclude_none=True)) for s in samples],
        )
        return self._c.total_changes - before

    def samples(
        self, start: datetime, end: datetime, symbol: str | None = None
    ) -> list[MarketSample]:
        rows = self._c.execute(
            "SELECT payload FROM market_samples WHERE at_ms>=? AND at_ms<?"
            " AND (? IS NULL OR symbol=?) ORDER BY at_ms, symbol",
            (to_epoch_ms(start), to_epoch_ms(end), symbol, symbol),
        )
        return [MarketSample.model_validate_json(r[0]) for r in rows]

    def add_scan(self, s: CoinScan) -> bool:
        cur = self._c.execute(
            "INSERT OR IGNORE INTO coin_scans VALUES (?,?,?)",
            (s.symbol, to_epoch_ms(s.as_of), s.model_dump_json(exclude_none=True)),
        )
        return cur.rowcount == 1

    def scans(self, start: datetime, end: datetime, symbol: str | None = None) -> list[CoinScan]:
        rows = self._c.execute(
            "SELECT payload FROM coin_scans WHERE as_of_ms>=? AND as_of_ms<?"
            " AND (? IS NULL OR symbol=?) ORDER BY as_of_ms, symbol",
            (to_epoch_ms(start), to_epoch_ms(end), symbol, symbol),
        )
        return [_scan(r[0]) for r in rows]

    def newest_scans(self) -> dict[str, CoinScan]:
        rows = self._c.execute(
            "SELECT s.payload FROM coin_scans s JOIN (SELECT symbol, MAX(as_of_ms) m"
            " FROM coin_scans GROUP BY symbol) l ON s.symbol=l.symbol AND s.as_of_ms=l.m"
        )
        found = [_scan(r[0]) for r in rows]
        return {s.symbol: s for s in found}

    # ----------------------------------------------------------- candidates
    def add_candidate(self, c: CandidateOutcome) -> None:
        self._c.execute(
            "INSERT INTO candidate_outcomes (symbol, as_of_ms, finished_ms, stage, payload)"
            " VALUES (?,?,?,?,?)",
            (
                c.symbol,
                to_epoch_ms(c.as_of),
                to_epoch_ms(c.finished_at),
                c.stage.value,
                c.model_dump_json(),
            ),
        )

    def candidates(self, limit: int = 50) -> list[CandidateOutcome]:
        """Newest first."""
        rows = self._c.execute(
            "SELECT payload FROM candidate_outcomes ORDER BY seq DESC LIMIT ?", (limit,)
        )
        return [CandidateOutcome.model_validate_json(r[0]) for r in rows]

    def refused_without_proposal(self) -> dict[str, tuple[str, ...]]:
        """Committee decision and reasons, where the market had changed before a proposal."""
        rows = self._c.execute(
            "SELECT payload FROM candidate_outcomes WHERE stage=?"
            " AND json_extract(payload, '$.proposal_id') IS NULL",
            (CandidateStage.REFUSED.value,),
        )
        found = [CandidateOutcome.model_validate_json(r[0]) for r in rows]
        return {c.decision_id: c.reasons for c in found if c.decision_id}

    def judged(self, symbol: str, setup_id: str) -> bool:
        """Was this setup judged before? A second opinion on the same setup is not asked."""
        final = [s.value for s in CandidateStage if s.judged]
        marks = ",".join("?" * len(final))
        row = self._c.execute(
            f"SELECT 1 FROM candidate_outcomes c, json_each(c.payload, '$.setups') s"  # noqa: S608
            f" WHERE c.symbol=? AND c.stage IN ({marks}) AND s.value=? LIMIT 1",
            (symbol, *final, setup_id),
        ).fetchone()
        return row is not None

    # --------------------------------------------------------------- health
    def note_health(self, h: SystemHealth) -> int:
        """Store the checks that differ from the last time. Returns how many."""
        rows = self._c.execute(
            "SELECT name, state FROM health_changes WHERE seq IN"
            " (SELECT MAX(seq) FROM health_changes GROUP BY name)"
        )
        last = dict(tuple(r) for r in rows)
        new = [c for c in h.checks if last.get(c.name) != c.state.value]
        self._c.executemany(
            "INSERT INTO health_changes (at_ms, name, state, detail) VALUES (?,?,?,?)",
            [(to_epoch_ms(h.as_of), c.name, c.state.value, c.detail) for c in new],
        )
        return len(new)

    def health_changes(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        rows = self._c.execute(
            "SELECT at_ms, name, state, detail FROM health_changes WHERE at_ms>=? AND at_ms<?"
            " ORDER BY seq",
            (to_epoch_ms(start), to_epoch_ms(end)),
        )
        return [
            {"at": from_epoch_ms(r[0]), "name": r[1], "state": r[2], "detail": r[3]} for r in rows
        ]

    # -------------------------------------------------------------- reports
    def add_report(self, r: PeriodReport) -> None:
        self._c.execute(
            "INSERT INTO period_reports VALUES (?,?,?,?,?,?)",
            (
                r.report_id,
                r.kind.value,
                to_epoch_ms(r.period_start),
                to_epoch_ms(r.generated_at),
                int(r.final),
                r.model_dump_json(),
            ),
        )

    def final_report(self, kind: PeriodKind, start: datetime) -> PeriodReport | None:
        row = self._c.execute(
            "SELECT payload FROM period_reports WHERE kind=? AND period_start_ms=? AND final=1",
            (kind.value, to_epoch_ms(start)),
        ).fetchone()
        return PeriodReport.model_validate_json(row[0]) if row else None

    def report(self, report_id: str) -> PeriodReport | None:
        row = self._c.execute(
            "SELECT payload FROM period_reports WHERE report_id=?", (report_id,)
        ).fetchone()
        return PeriodReport.model_validate_json(row[0]) if row else None

    def reports(self, limit: int = 100) -> list[dict[str, Any]]:
        """What there is, newest period first, without the content."""
        rows = self._c.execute(
            "SELECT report_id, kind, final, json_extract(payload, '$.label') label,"
            " json_extract(payload, '$.generated_at') generated_at FROM period_reports"
            " ORDER BY period_start_ms DESC, generated_at_ms DESC, kind LIMIT ?",
            (limit,),
        )
        return [{**dict(r), "final": bool(r["final"])} for r in rows]


def _scan(raw: str) -> CoinScan:
    body = json.loads(raw)
    body.setdefault("snapshot_id", None)
    return CoinScan.model_validate_json(json.dumps(body))
