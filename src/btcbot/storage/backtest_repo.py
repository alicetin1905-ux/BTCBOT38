"""Backtest runs, their journals and curves, and the uses of the final test period."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING

from btcbot.contracts.research import BacktestRun, BacktestTrade, EquityPoint, HoldoutUse
from btcbot.core.time import from_epoch_ms, to_epoch_ms
from btcbot.storage.strategy_repo import NotReproducibleError

if TYPE_CHECKING:
    from collections.abc import Iterator

Journals = Mapping[str, Sequence[BacktestTrade]]
Curves = Mapping[str, Sequence[EquityPoint]]


class HoldoutUsedError(RuntimeError):
    """This version has had its final test. A new version may take it, an old one not again."""


class BacktestRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    # ---------------------------------------------------------------- runs
    def save_run(self, run: BacktestRun, journals: Journals, curves: Curves, at: datetime) -> bool:
        """False if exactly this run is already stored; an error if it is stored otherwise."""
        if set(journals) != set(curves):
            raise ValueError("every account has a journal and a curve")
        stored = self.run(run.run_id)
        if stored is not None:
            same = stored == run and all(
                self.journal(run.run_id, k) == list(journals[k])
                and self.curve(run.run_id, k) == list(curves[k])
                for k in journals
            )
            if not same:
                raise NotReproducibleError(f"run {run.run_id} is stored with another result")
            return False
        with self._transaction():
            self._conn.execute(
                "INSERT INTO backtest_runs (run_id, created_at_ms, payload) VALUES (?,?,?)",
                (run.run_id, to_epoch_ms(at), run.model_dump_json()),
            )
            self._conn.executemany(
                "INSERT INTO backtest_trades (run_id, account, seq, payload) VALUES (?,?,?,?)",
                [
                    (run.run_id, k, n, t.model_dump_json())
                    for k, v in journals.items()
                    for n, t in enumerate(v, 1)
                ],
            )
            self._conn.executemany(
                "INSERT INTO backtest_equity (run_id, account, day, payload) VALUES (?,?,?,?)",
                [
                    (run.run_id, k, p.day.isoformat(), p.model_dump_json())
                    for k, v in curves.items()
                    for p in v
                ],
            )
        return True

    def run(self, run_id: str) -> BacktestRun | None:
        row = self._conn.execute(
            "SELECT payload FROM backtest_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        return BacktestRun.model_validate_json(row[0]) if row else None

    def run_ids(self, limit: int = 20) -> list[tuple[str, datetime]]:
        """Newest first."""
        return [
            (r[0], from_epoch_ms(r[1]))
            for r in self._conn.execute(
                "SELECT run_id, created_at_ms FROM backtest_runs"
                " ORDER BY created_at_ms DESC, run_id LIMIT ?",
                (limit,),
            )
        ]

    def journal(self, run_id: str, account: str) -> list[BacktestTrade]:
        return [
            BacktestTrade.model_validate_json(r[0])
            for r in self._conn.execute(
                "SELECT payload FROM backtest_trades WHERE run_id=? AND account=? ORDER BY seq",
                (run_id, account),
            )
        ]

    def curve(self, run_id: str, account: str) -> list[EquityPoint]:
        return [
            EquityPoint.model_validate_json(r[0])
            for r in self._conn.execute(
                "SELECT payload FROM backtest_equity WHERE run_id=? AND account=? ORDER BY day",
                (run_id, account),
            )
        ]

    # ---------------------------------------------------- final test period
    def start_holdout(
        self,
        run_id: str,
        key: tuple[str, str, str],
        start: datetime,
        end: datetime,
        at: datetime,
    ) -> int:
        """Record the use BEFORE the result is calculated: a crash still counts as a look.

        ``key`` = strategy, version, parameter hash. Returns how many other versions have
        used an overlapping period before.
        """
        with self._transaction():
            if self._conn.execute(
                "SELECT 1 FROM holdout_uses WHERE strategy_id=? AND strategy_version=?"
                " AND parameter_hash=?",
                key,
            ).fetchone():
                raise HoldoutUsedError(f"{key[0]} {key[1]} has had its final test")
            earlier = self._conn.execute(
                "SELECT COUNT(*) FROM holdout_uses WHERE start_ms<? AND end_ms>?",
                (to_epoch_ms(end), to_epoch_ms(start)),
            ).fetchone()[0]
            self._conn.execute(
                "INSERT INTO holdout_uses (strategy_id, strategy_version, parameter_hash, run_id,"
                " started_at_ms, start_ms, end_ms) VALUES (?,?,?,?,?,?,?)",
                (*key, run_id, to_epoch_ms(at), to_epoch_ms(start), to_epoch_ms(end)),
            )
        return int(earlier)

    def finish_holdout(self, use: HoldoutUse) -> None:
        self._conn.execute(
            "INSERT INTO holdout_results (strategy_id, strategy_version, parameter_hash, payload)"
            " VALUES (?,?,?,?)",
            (use.strategy_id, use.strategy_version, use.parameter_hash, use.model_dump_json()),
        )

    def holdout(self, strategy_id: str, version: str, parameter_hash: str) -> HoldoutUse | None:
        row = self._conn.execute(
            "SELECT payload FROM holdout_results WHERE strategy_id=? AND strategy_version=?"
            " AND parameter_hash=?",
            (strategy_id, version, parameter_hash),
        ).fetchone()
        return HoldoutUse.model_validate_json(row[0]) if row else None
