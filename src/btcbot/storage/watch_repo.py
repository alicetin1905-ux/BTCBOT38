"""Watched strategies: what was said cannot be changed, what it led to is recalculated."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime

from btcbot.contracts.watching import Watch, WatchedSignal, WatchPeriod, WatchResult
from btcbot.core.time import from_epoch_ms, to_epoch_ms


class WatchRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn

    def start(self, w: Watch) -> None:
        self._c.execute(
            "INSERT INTO watches VALUES (?,?,?,?)",
            (w.watch_id, w.strategy_id, to_epoch_ms(w.started_at), w.model_dump_json()),
        )

    def newest(self) -> dict[str, Watch]:
        """The last watch of every strategy. An earlier one is kept, but no longer followed."""
        rows = self._c.execute("SELECT payload FROM watches ORDER BY started_ms")
        found = [Watch.model_validate_json(r[0]) for r in rows]
        return {w.strategy_id: w for w in found}

    def judged_until(self, w: Watch) -> datetime | None:
        row = self._c.execute(
            "SELECT MAX(end_ms) FROM watch_periods WHERE watch_id=?", (w.watch_id,)
        ).fetchone()
        return None if row[0] is None else from_epoch_ms(row[0])

    def periods(self, watch_id: str) -> list[WatchPeriod]:
        rows = self._c.execute(
            "SELECT payload FROM watch_periods WHERE watch_id=? ORDER BY start_ms", (watch_id,)
        )
        return [WatchPeriod.model_validate_json(r[0]) for r in rows]

    def totals(self, watch_id: str) -> dict[str, int]:
        row = self._c.execute(
            "SELECT COALESCE(SUM(json_extract(payload, '$.missing_bars')), 0) FROM watch_periods"
            " WHERE watch_id=?",
            (watch_id,),
        ).fetchone()
        errors = self._c.execute(
            "SELECT COALESCE(SUM(e.value), 0) FROM watch_periods p,"
            " json_each(p.payload, '$.errors') e WHERE p.watch_id=?",
            (watch_id,),
        ).fetchone()
        return {"missing_bars": row[0], "errors": errors[0]}

    def add_period(self, w: Watch, p: WatchPeriod, signals: Sequence[WatchedSignal]) -> None:
        """A period and its signals, or nothing. It starts where the last one ended."""
        if p.watch_id != w.watch_id:
            raise ValueError("a period of another watch")
        if any(not p.start < x.signal.as_of <= p.end for x in signals):
            raise ValueError("a signal outside its period")
        self._c.execute("BEGIN IMMEDIATE")
        try:
            if (self.judged_until(w) or w.started_at) != p.start:
                raise ValueError("a period must follow the last one")
            self._c.execute(
                "INSERT INTO watch_periods VALUES (?,?,?,?)",
                (w.watch_id, to_epoch_ms(p.start), to_epoch_ms(p.end), p.model_dump_json()),
            )
            self._c.executemany(
                "INSERT INTO watch_signals VALUES (?,?,?,?,?)",
                [
                    (
                        w.watch_id,
                        to_epoch_ms(x.signal.as_of),
                        x.signal.symbol,
                        x.signal.model_dump_json(),
                        x.btc.model_dump_json() if x.btc is not None else None,
                    )
                    for x in signals
                ],
            )
        except BaseException:
            self._c.execute("ROLLBACK")
            raise
        self._c.execute("COMMIT")

    def signals(self, watch_id: str) -> list[WatchedSignal]:
        rows = self._c.execute(
            "SELECT signal, btc FROM watch_signals WHERE watch_id=? ORDER BY as_of_ms, symbol",
            (watch_id,),
        )
        return [
            WatchedSignal.model_validate_json(
                json.dumps({"signal": json.loads(s), "btc": json.loads(b) if b else None})
            )
            for s, b in rows
        ]

    def put_result(self, r: WatchResult) -> None:
        self._c.execute(
            "INSERT INTO watch_results VALUES (?,?,?) ON CONFLICT (watch_id) DO UPDATE"
            " SET until_ms=excluded.until_ms, payload=excluded.payload",
            (r.watch_id, to_epoch_ms(r.until), r.model_dump_json()),
        )

    def result(self, watch_id: str) -> WatchResult | None:
        row = self._c.execute(
            "SELECT payload FROM watch_results WHERE watch_id=?", (watch_id,)
        ).fetchone()
        return WatchResult.model_validate_json(row[0]) if row else None
