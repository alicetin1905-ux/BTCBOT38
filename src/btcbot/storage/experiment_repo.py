"""Proposals and experiments of the Strategy Challenger. Append-only."""

from __future__ import annotations

import sqlite3

from btcbot.contracts.experiments import ChangeProposal, Experiment, ExperimentResult
from btcbot.core.time import to_epoch_ms


class ExperimentRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn

    def add_proposal(self, p: ChangeProposal) -> bool:
        """False if exactly this idea is stored already."""
        if self.proposal(p.proposal_id) is not None:
            return False
        self._c.execute(
            "INSERT INTO change_proposals VALUES (?,?,?,?)",
            (p.proposal_id, p.strategy_id, to_epoch_ms(p.created_at), p.model_dump_json()),
        )
        return True

    def proposal(self, proposal_id: str) -> ChangeProposal | None:
        row = self._c.execute(
            "SELECT payload FROM change_proposals WHERE proposal_id=?", (proposal_id,)
        ).fetchone()
        return ChangeProposal.model_validate_json(row[0]) if row else None

    def proposals(self) -> list[ChangeProposal]:
        rows = self._c.execute("SELECT payload FROM change_proposals ORDER BY rowid")
        return [ChangeProposal.model_validate_json(r[0]) for r in rows]

    def attempts(self, strategy_id: str) -> int:
        """Experiments started on this strategy, finished or not."""
        row = self._c.execute(
            "SELECT COUNT(*) FROM experiments WHERE strategy_id=?", (strategy_id,)
        ).fetchone()
        return int(row[0])

    def start(self, e: Experiment) -> None:
        self._c.execute(
            "INSERT INTO experiments VALUES (?,?,?,?,?,?)",
            (
                e.experiment_id,
                e.proposal_id,
                e.strategy_id,
                e.attempt,
                to_epoch_ms(e.started_at),
                e.model_dump_json(),
            ),
        )

    def finish(self, r: ExperimentResult) -> None:
        self._c.execute(
            "INSERT INTO experiment_results VALUES (?,?)", (r.experiment_id, r.model_dump_json())
        )

    def experiments(self) -> list[tuple[Experiment, ExperimentResult | None]]:
        rows = self._c.execute(
            "SELECT e.payload, r.payload FROM experiments e"
            " LEFT JOIN experiment_results r USING (experiment_id) ORDER BY e.rowid"
        )
        return [
            (
                Experiment.model_validate_json(a),
                ExperimentResult.model_validate_json(b) if b else None,
            )
            for a, b in rows
        ]
