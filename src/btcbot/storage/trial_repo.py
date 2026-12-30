"""The AI trial: what was written and decided cannot be changed, results are recalculated."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from btcbot.contracts.trial import Playbook, Side, Trial, TrialDecision, TrialEntry, TrialOutcome
from btcbot.contracts.watching import WatchResult
from btcbot.core.time import to_epoch_ms


class TrialRepository:
    """``practice``: the decisions and trades of the practice account (D-180)."""

    def __init__(self, conn: sqlite3.Connection, practice: bool = False) -> None:
        self._c = conn
        kind = "practice" if practice else "trial"  # never a text from outside
        self._decisions, self._entries = f"{kind}_decisions", f"{kind}_entries"

    def _one(self, sql: str, *with_: object) -> str | None:
        row = self._c.execute(sql, with_).fetchone()
        return None if row is None else str(row[0])

    # ------------------------------------------------------------- the trial
    def start(self, t: Trial) -> None:
        self._c.execute(
            "INSERT INTO trials VALUES (?,?,?)",
            (t.trial_id, to_epoch_ms(t.started_at), t.model_dump_json()),
        )

    def newest(self) -> Trial | None:
        found = self._one("SELECT payload FROM trials ORDER BY started_ms DESC LIMIT 1")
        return Trial.model_validate_json(found) if found else None

    # ------------------------------------------------------------- playbooks
    def add_playbook(self, p: Playbook) -> None:
        self._c.execute(
            "INSERT INTO trial_playbooks VALUES (?,?,?,?,?)",
            (p.playbook_id, p.trial_id, p.number, to_epoch_ms(p.made_at), p.model_dump_json()),
        )

    def playbook(self, trial_id: str) -> Playbook | None:
        """The one that counts now."""
        found = self._one(
            "SELECT payload FROM trial_playbooks WHERE trial_id=? ORDER BY number DESC LIMIT 1",
            trial_id,
        )
        return Playbook.model_validate_json(found) if found else None

    def playbooks(self, trial_id: str) -> list[Playbook]:
        """All of them, newest first."""
        rows = self._c.execute(
            "SELECT payload FROM trial_playbooks WHERE trial_id=? ORDER BY number DESC", (trial_id,)
        )
        return [Playbook.model_validate_json(r[0]) for r in rows]

    # ------------------------------------------------------------- decisions
    def add_decision(self, d: TrialDecision) -> None:
        self._c.execute(
            f"INSERT INTO {self._decisions} VALUES (?,?,?,?,?,?)",  # noqa: S608
            (
                d.decision_id,
                d.trial_id,
                to_epoch_ms(d.as_of),
                to_epoch_ms(d.enters_at),
                d.outcome.value,
                d.model_dump_json(),
            ),
        )

    def decisions(self, trial_id: str, limit: int = -1) -> list[TrialDecision]:
        """Newest first."""
        rows = self._c.execute(
            f"SELECT payload FROM {self._decisions} WHERE trial_id=?"  # noqa: S608
            " ORDER BY as_of_ms DESC LIMIT ?",
            (trial_id, limit),
        )
        return [TrialDecision.model_validate_json(r[0]) for r in rows]

    def first_asked(self, trial_id: str) -> datetime | None:
        found = self._one(
            f"SELECT payload FROM {self._decisions} WHERE trial_id=?"  # noqa: S608
            " ORDER BY as_of_ms LIMIT 1",
            trial_id,
        )
        return TrialDecision.model_validate_json(found).as_of if found else None

    def last_asked(self, trial_id: str) -> datetime | None:
        found = self.decisions(trial_id, 1)
        return found[0].as_of if found else None

    def counts(self, trial_id: str) -> dict[str, int]:
        rows = self._c.execute(
            f"SELECT outcome, COUNT(*) FROM {self._decisions}"  # noqa: S608
            " WHERE trial_id=? GROUP BY outcome",
            (trial_id,),
        )
        return {o.value: 0 for o in TrialOutcome} | {r[0]: r[1] for r in rows}

    # --------------------------------------------------------------- entries
    def waiting(self, trial_id: str) -> list[TrialDecision]:
        """Decisions with a trade that was not checked yet, oldest first."""
        rows = self._c.execute(
            f"SELECT payload FROM {self._decisions} d WHERE trial_id=?"  # noqa: S608
            " AND outcome='TRADE' AND NOT EXISTS"
            f" (SELECT 1 FROM {self._entries} e WHERE e.decision_id = d.decision_id)"
            " ORDER BY as_of_ms",
            (trial_id,),
        )
        return [TrialDecision.model_validate_json(r[0]) for r in rows]

    def add_entries(self, d: TrialDecision, entries: list[TrialEntry]) -> None:
        """All trades of a decision, or nothing."""
        if sorted(p.symbol for p in d.wanted) != sorted(e.signal.symbol for e in entries):
            raise ValueError("every trade of the decision is checked, and no other")
        if any(e.decision_id != d.decision_id or e.signal.as_of != d.enters_at for e in entries):
            raise ValueError("an entry of another decision or moment")
        self._c.execute("BEGIN IMMEDIATE")
        try:
            self._c.executemany(
                f"INSERT INTO {self._entries} VALUES (?,?,?)",  # noqa: S608
                [(e.decision_id, e.signal.symbol, e.model_dump_json()) for e in entries],
            )
        except BaseException:
            self._c.execute("ROLLBACK")
            raise
        self._c.execute("COMMIT")

    def entries(self, trial_id: str) -> list[TrialEntry]:
        rows = self._c.execute(
            f"SELECT e.payload FROM {self._entries} e"  # noqa: S608
            f" JOIN {self._decisions} d USING (decision_id)"
            " WHERE d.trial_id=? ORDER BY d.enters_ms, e.symbol",
            (trial_id,),
        )
        return [TrialEntry.model_validate_json(r[0]) for r in rows]

    # --------------------------------------------------------------- results
    def put_result(self, trial_id: str, side: Side, r: WatchResult) -> None:
        self._c.execute(
            "INSERT INTO trial_results VALUES (?,?,?,?) ON CONFLICT (trial_id, side) DO UPDATE"
            " SET until_ms=excluded.until_ms, payload=excluded.payload",
            (trial_id, side.value, to_epoch_ms(r.until), r.model_dump_json()),
        )

    def result(self, trial_id: str, side: Side) -> WatchResult | None:
        found = self._one(
            "SELECT payload FROM trial_results WHERE trial_id=? AND side=?", trial_id, side.value
        )
        return WatchResult.model_validate_json(found) if found else None
