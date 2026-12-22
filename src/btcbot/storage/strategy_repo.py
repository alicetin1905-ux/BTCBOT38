"""Strategy versions, evidence, status, tournament runs and journals. Append-only."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from btcbot.contracts.research import StrategyStatus
from btcbot.contracts.tournament import SignalTrade, TournamentRun, ValidationRun
from btcbot.core.time import from_epoch_ms, to_epoch_ms


class NotReproducibleError(RuntimeError):
    """The same inputs gave another result than the stored one."""


class StrategyRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # ------------------------------------------------------------- versions
    def add_version(
        self, strategy_id: str, version: str, parameter_hash: str, at: datetime, body: Any
    ) -> None:
        self._conn.execute(
            "INSERT INTO strategy_versions (strategy_id, version, parameter_hash, created_at_ms,"
            " payload) VALUES (?,?,?,?,?)",
            (strategy_id, version, parameter_hash, to_epoch_ms(at), json.dumps(body)),
        )

    def version(self, strategy_id: str, version: str) -> tuple[str, datetime, Any] | None:
        row = self._conn.execute(
            "SELECT parameter_hash, created_at_ms, payload FROM strategy_versions"
            " WHERE strategy_id=? AND version=?",
            (strategy_id, version),
        ).fetchone()
        return (row[0], from_epoch_ms(row[1]), json.loads(row[2])) if row else None

    def versions(self) -> list[tuple[str, str]]:
        rows = self._conn.execute(
            "SELECT strategy_id, version FROM strategy_versions ORDER BY strategy_id, created_at_ms"
        )
        return [(r[0], r[1]) for r in rows]

    # --------------------------------------------------------------- status
    def add_status(
        self,
        strategy_id: str,
        version: str,
        status: StrategyStatus,
        at: datetime,
        by: str,
        reason: str,
    ) -> None:
        self._conn.execute(
            "INSERT INTO strategy_status (strategy_id, version, status, at_ms, by_whom, reason)"
            " VALUES (?,?,?,?,?,?)",
            (strategy_id, version, status.value, to_epoch_ms(at), by, reason),
        )

    def status_history(
        self, strategy_id: str, version: str
    ) -> list[tuple[StrategyStatus, datetime, str, str]]:
        """(status, time, by whom, reason), newest first."""
        rows = self._conn.execute(
            "SELECT status, at_ms, by_whom, reason FROM strategy_status"
            " WHERE strategy_id=? AND version=? ORDER BY seq DESC",
            (strategy_id, version),
        )
        return [(StrategyStatus(r[0]), from_epoch_ms(r[1]), r[2], r[3]) for r in rows]

    # ------------------------------------------------------------- evidence
    def add_validation(self, run: ValidationRun) -> None:
        self._conn.execute(
            "INSERT INTO validation_runs (run_id, stage, strategy_id, version, finished_at_ms,"
            " payload) VALUES (?,?,?,?,?,?)",
            (
                run.run_id,
                run.stage.value,
                run.strategy_id,
                run.strategy_version,
                to_epoch_ms(run.finished_at),
                run.model_dump_json(),
            ),
        )

    def validations(self, strategy_id: str, version: str) -> list[ValidationRun]:
        """Oldest first, in order of arrival."""
        rows = self._conn.execute(
            "SELECT payload FROM validation_runs WHERE strategy_id=? AND version=? ORDER BY rowid",
            (strategy_id, version),
        )
        return [ValidationRun.model_validate_json(r[0]) for r in rows]

    # ----------------------------------------------------------- tournament
    def save_run(
        self, run: TournamentRun, journals: Mapping[str, Sequence[SignalTrade]], at: datetime
    ) -> bool:
        """Store a run with its journals. False if exactly this run is already stored."""
        ids = {r.strategy_id for r in run.results}
        if set(journals) != ids or any(
            t.strategy_id != k for k, trades in journals.items() for t in trades
        ):
            raise ValueError("every strategy has its own journal, with its own trades only")
        stored = self.run(run.run_id)
        if stored is not None:
            same = stored == run and all(
                self.journal(run.run_id, k) == list(v) for k, v in journals.items()
            )
            if not same:
                raise NotReproducibleError(f"run {run.run_id} is stored with another result")
            return False
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                "INSERT INTO tournament_runs (run_id, created_at_ms, payload) VALUES (?,?,?)",
                (run.run_id, to_epoch_ms(at), run.model_dump_json()),
            )
            self._conn.executemany(
                "INSERT INTO tournament_trades (run_id, strategy_id, seq, payload)"
                " VALUES (?,?,?,?)",
                [
                    (run.run_id, k, n, t.model_dump_json())
                    for k, trades in journals.items()
                    for n, t in enumerate(trades, 1)
                ],
            )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        return True

    def run(self, run_id: str) -> TournamentRun | None:
        row = self._conn.execute(
            "SELECT payload FROM tournament_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        return TournamentRun.model_validate_json(row[0]) if row else None

    def run_ids(self, limit: int = 20) -> list[tuple[str, datetime]]:
        """Newest first."""
        rows = self._conn.execute(
            "SELECT run_id, created_at_ms FROM tournament_runs ORDER BY rowid DESC LIMIT ?",
            (limit,),
        )
        return [(r[0], from_epoch_ms(r[1])) for r in rows]

    def journal(self, run_id: str, strategy_id: str) -> list[SignalTrade]:
        rows = self._conn.execute(
            "SELECT payload FROM tournament_trades WHERE run_id=? AND strategy_id=? ORDER BY seq",
            (run_id, strategy_id),
        )
        return [SignalTrade.model_validate_json(r[0]) for r in rows]
