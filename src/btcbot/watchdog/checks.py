"""The checks of spec §23. They read, they never repair and never touch a position.

A check that cannot be done is UNKNOWN, and that counts as a reason not to open anything.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from pydantic import ValidationError

from btcbot.account.engine import Account, sign, unrealised
from btcbot.btc_influence.engine import BTC
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.events import SourceState
from btcbot.contracts.market import QualityIssueKind
from btcbot.contracts.operations import CheckState, HealthCheck, Heartbeat, SystemHealth
from btcbot.contracts.paper import LedgerKind
from btcbot.contracts.trading import TradeState
from btcbot.core.time import ensure_utc, from_epoch_ms, to_epoch_ms
from btcbot.events.registry import enabled_sources
from btcbot.events.risk import source_health
from btcbot.storage.db import latest_version
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.live_repo import MICRO, TICKER, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.paper_repo import PaperRepository

OK, WARNING, FAILED, UNKNOWN = CheckState
ZERO = Decimal(0)
Answer = tuple[CheckState, str]
NO_DESK = "the market process does not run (python -m btcbot.orchestrator)"


def _names(xs: Sequence[str], most: int = 5) -> str:
    more = f" and {len(xs) - most} more" if len(xs) > most else ""
    return ", ".join(xs[:most]) + more


def _age(td: timedelta) -> str:
    s = int(td.total_seconds())
    return f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h"


@dataclass(frozen=True)
class Watchdog:
    conn: sqlite3.Connection
    cfg: AppConfig
    now: datetime

    # --------------------------------------------------------------- parts
    def _beat(self, name: str = "market") -> tuple[Heartbeat | None, str]:
        """The heartbeat if it is recent, else why not."""
        h = LiveRepository(self.conn).beats().get(name)
        if h is None:
            return None, NO_DESK
        age = self.now - h.at
        if age < timedelta(seconds=-1):
            return None, "the market process reported from the future: a clock is wrong"
        if age > timedelta(seconds=self.cfg.watchdog.heartbeat_seconds):
            return None, f"the market process has been silent for {_age(age)}"
        return h, ""

    def database(self) -> Answer:
        row = self.conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        if row[0] != latest_version():
            return FAILED, f"database version {row[0]}, this program needs {latest_version()}"
        return OK, f"readable, version {row[0]}"

    def application(self) -> Answer:
        h, why = self._beat()
        if h is None:
            return FAILED, why
        return OK, f"running for {_age(self.now - h.started_at)}"

    def trading(self) -> Answer:
        """The part that judges candidates and follows open positions."""
        h, why = self._beat("trading")
        if h is None:
            return FAILED, why.replace("the market process", "the trading loop")
        busy = h.details.get("deciding")
        return OK, f"running on paper{f', judging {busy}' if busy else ''}"

    def websocket(self) -> Answer:
        h, why = self._beat()
        if h is None:
            return UNKNOWN, why
        if not h.details.get("connects"):
            return FAILED, "no connection was made yet"
        if h.details.get("streams_fresh"):
            return OK, f"every stream delivers; {h.details.get('disconnects')} disconnects"
        return FAILED, f"{h.details['stale_count']} silent streams: {h.details['stale_streams']}"

    def rest(self) -> Answer:
        h = LiveRepository(self.conn).beats().get("rest")
        if h is None:
            return UNKNOWN, "never tried"
        if h.details.get("reachable"):
            return OK, f"reached {_age(self.now - h.at)} ago"
        return WARNING, (
            "not reachable: contract specifications, funding history and quick repair of "
            f"missing candles are not available ({h.details.get('error')})"
        )

    def freshness(self) -> Answer:
        found = LiveRepository(self.conn).latest(TICKER)
        limit = timedelta(seconds=float(self.cfg.data.ticker_stale_after_seconds))
        old = [
            s for s in self.cfg.universe.symbols if s not in found or self.now - found[s][0] > limit
        ]
        if old:
            return FAILED, f"no recent price for {_names(old)}"
        return OK, f"a price of every coin within {_age(limit)}"

    def clock(self) -> Answer:
        """Exchange time against our own, and nothing stored from the future."""
        late, limit = [], timedelta(seconds=float(self.cfg.microstructure.max_feed_delay_seconds))
        found = LiveRepository(self.conn).latest(TICKER)
        for s, (at, t) in found.items():
            if abs(at - ensure_utc(datetime.fromisoformat(t["source_ts"]))) > limit:
                late.append(s)
        repo = MarketRepository(self.conn)
        ahead = [
            s
            for s in self.cfg.universe.symbols
            if any((t := repo.last_open_time(s, tf)) and t > self.now for tf in Timeframe)
        ]
        if ahead:
            return FAILED, f"stored candles from the future: {_names(ahead)}"
        if late:
            return FAILED, f"exchange time differs more than {_age(limit)}: {_names(late)}"
        return (OK, "exchange time agrees with ours") if found else (UNKNOWN, "no live data yet")

    def candles(self) -> Answer:
        w, step = self.cfg.watchdog, Timeframe.M5.duration
        # The newest bar gets a minute to arrive.
        end = from_epoch_ms(to_epoch_ms(self.now - timedelta(minutes=1)) // 300_000 * 300_000)
        start = end - timedelta(days=w.history_days)
        repo, bad = MarketRepository(self.conn), []
        for s in self.cfg.universe.symbols:
            missing = (end - start) // step - repo.bar_count(s, Timeframe.M5, start, end)
            if missing > w.max_missing_bars:
                bad.append(f"{s} {missing}")
        if bad:
            return FAILED, f"missing 5M bars in {w.history_days} days: {_names(bad, 10)}"
        return OK, f"complete over {w.history_days} days"

    def order_books(self) -> Answer:
        found, (h, why) = LiveRepository(self.conn).latest(MICRO), self._beat()
        if h is None:
            return UNKNOWN, why
        off = [
            s
            for s in self.cfg.universe.symbols
            if s not in found or found[s][1]["state"] == "DATA_UNAVAILABLE"
        ]
        if not off:
            return OK, "synchronised for every coin"
        state = FAILED if BTC in off or len(off) == len(self.cfg.universe.symbols) else WARNING
        return state, f"no usable order book or trade flow for {_names(off)}"

    def spreads(self) -> Answer:
        h, why = self._beat()
        if h is None:
            return UNKNOWN, why
        most = self.cfg.watchdog.max_spread_bps
        found = LiveRepository(self.conn).latest(MICRO)
        wide = [
            f"{s} {m['spread_bps']:.1f} bps"
            for s, (_, m) in found.items()
            if m["spread_bps"] is not None and m["spread_bps"] > most
        ]
        return (WARNING, f"abnormal: {_names(wide)}") if wide else (OK, f"none above {most:g} bps")

    def scans(self) -> Answer:
        found = LiveRepository(self.conn).newest_scans()
        limit = timedelta(minutes=self.cfg.watchdog.scan_minutes)
        names = self.cfg.universe.symbols
        old = [s for s in names if s not in found or self.now - found[s].as_of > limit]
        failed = [s for s in names if s in found and found[s].error]
        if old:
            return FAILED, f"no judgement in the last {_age(limit)} for {_names(old)}"
        return (FAILED, f"failed for {_names(failed)}") if failed else (OK, "every coin is judged")

    def events(self) -> Answer:
        repo = EventRepository(self.conn)
        specs = [s.spec for s in enabled_sources(self.cfg.events)]
        health = [source_health(s, repo.fetches(self.now, s.source_id), self.now) for s in specs]
        gone = [
            h.source_id
            for h in health
            if h.is_calendar and h.state in (SourceState.NEVER_FETCHED, SourceState.STALE)
        ]
        if gone:
            return FAILED, f"calendar not up to date: {_names(gone)}"
        rest = [f"{h.source_id} {h.state.value}" for h in health if h.state is not SourceState.OK]
        return (WARNING, _names(rest)) if rest else (OK, f"{len(health)} sources up to date")

    def ai_answers(self) -> Answer:
        since = to_epoch_ms(self.now - timedelta(days=1))
        rows = self.conn.execute(
            "SELECT json_extract(payload, '$.status'), COUNT(*) FROM ai_calls"
            " WHERE started_at_ms >= ? GROUP BY 1",
            (since,),
        )
        n = Counter({r[0]: r[1] for r in rows})
        total, good = sum(n.values()), n["OK"]
        if not total:
            return OK, "no question to the model in the last 24 h"
        if good == total:
            return OK, f"all {total} answers of the last 24 h were usable"
        bad = ", ".join(f"{v} {k}" for k, v in sorted(n.items()) if k != "OK")
        return (WARNING if good else FAILED), f"{good} of {total} answers usable; {bad}"

    def duplicates(self) -> Answer:
        rows = self.conn.execute(
            "SELECT strategy_id, setup_id, COUNT(*) FROM trade_states WHERE entered=1"
            " GROUP BY 1, 2 HAVING COUNT(*) > 1"
        ).fetchall()
        if rows:
            return FAILED, f"entered more than once: {_names([f'{r[0]} {r[1]}' for r in rows])}"
        return OK, "no setup was entered twice"

    def ledger(self) -> Answer:
        """The money in the ledger, per position and in total, against the positions."""
        repo = PaperRepository(self.conn)
        found = repo.account()
        if found is None:
            return OK, "there is no paper account yet"
        book: dict[tuple[str | None, LedgerKind], Decimal] = {}
        ledger = repo.ledger()
        for e in ledger:
            key = (e.position_id, e.kind)
            book[key] = book.get(key, ZERO) + e.amount
        positions, wrong = repo.positions(), []
        for p in positions:
            have = tuple(
                book.pop((p.position_id, k), ZERO)
                for k in (LedgerKind.PNL, LedgerKind.FEE, LedgerKind.FUNDING)
            )
            if have != (p.realised_pnl, -p.fees_paid, -p.funding_paid):
                wrong.append(p.position_id)
        wrong += [str(k[0]) for k in book if k[1] is not LedgerKind.START]
        if wrong:
            return FAILED, f"ledger and position differ: {_names(sorted(set(wrong)))}"
        a, marks = Account.load(self.cfg.reporting.timezone, ledger, ()), repo.marks()
        held = [p for p in positions if p.closed_at is None]
        if any(p.symbol not in marks for p in held):
            return FAILED, "an open position has no price"
        equity = a.wallet + sum((unrealised(p, marks[p.symbol][0]) for p in held), ZERO)
        if abs(equity - found[2]) > Decimal("0.0001"):
            return FAILED, f"equity is {equity} by calculation and {found[2]} as stored"
        return OK, f"{len(ledger)} entries agree with {len(positions)} positions"

    def protection(self) -> Answer:
        """Every open position has valid levels, and a stop that the price has not passed."""
        repo = PaperRepository(self.conn)
        try:
            held = repo.positions(open_only=True)
        except ValidationError as e:
            return FAILED, f"a position is not valid: {e.errors()[0]['msg']}"
        marks = repo.marks()
        passed = [
            p.symbol
            for p in held
            if p.symbol in marks
            and (marks[p.symbol][0] - p.current_stop_loss) * sign(p.direction) < 0
        ]
        if passed:
            return FAILED, f"still open beyond the stop-loss: {_names(passed)}"
        return OK, f"{len(held)} open positions, each with a stop-loss and three take-profits"

    def position_states(self) -> Answer:
        repo = PaperRepository(self.conn)
        held, marks = repo.positions(open_only=True), repo.marks()
        wrong = [p.position_id for p in held if repo.state(p.proposal_id) is not p.state]
        closed = self.conn.execute(
            "SELECT s.entity_id FROM trade_states s LEFT JOIN trade_proposals p"
            " ON p.proposal_id=s.entity_id WHERE s.state IN (?,?,?)",
            (TradeState.OPEN.value, TradeState.PARTIAL_TP1.value, TradeState.PARTIAL_TP2.value),
        ).fetchall()
        known = {p.proposal_id for p in held}
        wrong += [r[0] for r in closed if r[0] not in known]
        if wrong:
            return FAILED, f"state and position differ: {_names(wrong)}"
        most = self.cfg.risk.max_simultaneous_positions
        if len(held) > most:
            return FAILED, f"{len(held)} open positions, {most} allowed"
        limit = timedelta(seconds=self.cfg.watchdog.follow_seconds)
        old = [p.symbol for p in held if self.now - marks[p.symbol][1] > limit]
        if old:
            return FAILED, f"open positions are not being followed: {_names(old)}"
        return OK, f"{len(held)} open positions, all followed"

    def recent_problems(self) -> Answer:
        since = self.now - timedelta(minutes=self.cfg.watchdog.error_minutes)
        rows = self.conn.execute(
            "SELECT kind, COUNT(*) FROM data_quality_events WHERE detected_at_ms >= ?"
            " AND severity <> 'INFO' AND kind <> ? GROUP BY kind ORDER BY kind",
            (to_epoch_ms(since), QualityIssueKind.ACCESS_BLOCKED.value),  # shown under REST
        ).fetchall()
        span = f"the last {self.cfg.watchdog.error_minutes} min"
        if rows:
            return WARNING, f"in {span}: " + ", ".join(f"{r[1]} {r[0]}" for r in rows)
        return OK, f"none in {span}"


#: Name, method, and whether a new position needs it.
CHECKS: tuple[tuple[str, Callable[[Watchdog], Answer], bool], ...] = (
    ("database", Watchdog.database, True),
    ("application", Watchdog.application, True),
    ("trading loop", Watchdog.trading, True),
    ("websocket", Watchdog.websocket, True),
    ("rest", Watchdog.rest, False),
    ("data freshness", Watchdog.freshness, True),
    ("clock", Watchdog.clock, True),
    ("candles", Watchdog.candles, True),
    ("order books", Watchdog.order_books, True),
    ("spreads", Watchdog.spreads, False),
    ("market scan", Watchdog.scans, True),
    ("news and calendars", Watchdog.events, True),
    ("AI answers", Watchdog.ai_answers, False),
    ("duplicate signals", Watchdog.duplicates, True),
    ("profit and loss", Watchdog.ledger, True),
    ("stop-loss and take-profit", Watchdog.protection, True),
    ("position states", Watchdog.position_states, True),
    ("recent data problems", Watchdog.recent_problems, False),
)


def examine(conn: sqlite3.Connection, cfg: AppConfig, now: datetime) -> SystemHealth:
    w, out = Watchdog(conn, cfg, now), []
    for name, check, required in CHECKS:
        try:
            state, detail = check(w)
        except Exception as e:  # a check that breaks must not hide the others
            state, detail = UNKNOWN, f"could not be checked: {type(e).__name__}: {e}"[:300]
        out.append(HealthCheck(name=name, state=state, detail=detail, required=required))
    return SystemHealth(as_of=now, checks=tuple(out))
