"""An invented trading desk for the Phase 12 tests. NOTHING in it is market data.

``python -m tests.dashboard_helpers FILE`` writes it to a new database, for the browser
tests in ``frontend/e2e``. The prices are round numbers on purpose.
"""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from btcbot.backtest import metrics, watch
from btcbot.backtest.simulate import Simulation
from btcbot.committee.engine import Committee
from btcbot.contracts.analysis import MicrostructureAssessment
from btcbot.contracts.committee import AgentRole, CallStage
from btcbot.contracts.common import SignalAction, Timeframe
from btcbot.contracts.market import Candle, Ticker
from btcbot.contracts.memory import Alternative
from btcbot.contracts.operations import (
    CandidateOutcome,
    CandidateStage,
    CoinScan,
    Heartbeat,
    MarketSample,
    PeriodKind,
    StrategyNote,
)
from btcbot.contracts.paper import AccountKind
from btcbot.contracts.research import BacktestSegment, EquityPoint
from btcbot.contracts.supervision import SupervisorVerdict
from btcbot.contracts.watching import WatchPeriod, WatchResult
from btcbot.core.time import from_epoch_ms, local_date, to_epoch_ms, utc_now
from btcbot.events.registry import enabled_sources
from btcbot.quant.series import Bars
from btcbot.reporting.make import make
from btcbot.reporting.periods import period_of
from btcbot.risk.engine import Evidence
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.db import connect
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.live_repo import MICRO, TICKER, VIEW, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.watch_repo import WatchRepository
from tests.backtest_helpers import trade
from tests.committee_helpers import Scripted, ai_cfg, by, make_snapshot, signal
from tests.event_helpers import healthy, macro, report
from tests.memory_helpers import record, result, review_of
from tests.paper_helpers import BTC, ETH, M5, SOL, Desk, instrument, proposal
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg

D = Decimal
CFG = cfg()
COINS = CFG.universe.symbols
ZONE = CFG.reporting.timezone


def floor(t: datetime, minutes: int) -> datetime:
    size = minutes * 60_000
    return from_epoch_ms(to_epoch_ms(t) // size * size)


def floor5(t: datetime) -> datetime:
    return floor(t, 5)


def bars(symbol: str, tf: Timeframe, end: datetime, n: int, level: float) -> list[Candle]:
    """A smooth wave around ``level``; the last bar is the last one closed at ``end``."""
    end = floor(end, int(tf.duration.total_seconds()) // 60)
    start, out, last = end - n * tf.duration, [], level
    phase = 1 + COINS.index(symbol)
    for i in range(n):
        o, c = last, round(level * (1 + 0.004 * math.sin(i / 7 * phase + phase)), 4)
        out.append(
            candle(i, o, max(o, c), min(o, c), c, tf=tf, start=start).model_copy(
                update={"symbol": symbol}
            )
        )
        last = c
    return out


def ticker(symbol: str, at: datetime, price: str) -> Ticker:
    return Ticker.model_validate(
        {
            "symbol": symbol,
            "source": "bybit.ws",
            "source_ts": at,
            "ingest_ts": at,
            "last_price": price,
            "funding_rate": "0.0001",
            "next_funding_time": at + timedelta(hours=3),
            "open_interest": "50000.5",
            "turnover_24h": "1000000",
        }
    )


def book(symbol: str, at: datetime) -> MicrostructureAssessment:
    return MicrostructureAssessment.model_validate(
        {
            "symbol": symbol,
            "as_of": at,
            "state": "BUY_PRESSURE",
            "book_synchronised": True,
            "quality_score": 91.5,
            "mid_price": "100.05",
            "spread_bps": 1.25,
            "bid_depth_usdt": {5: "20000", 10: "45000", 20: "90000"},
            "ask_depth_usdt": {5: "15000", 10: "30000", 20: "60000"},
            "imbalance": 0.2,
            "cvd": "-12345.6",
            "buy_sell_ratio": 1.4,
            "est_slippage_bps": 0.8,
            "reasons": ("synthetic",),
        }
    )


def look(at: datetime) -> dict[str, Any]:
    """The full view of one coin, in the form that ``tournament.scan`` stores."""
    zone = {
        "kind": "FVG",
        "low": 98.5,
        "high": 99,
        "favours": "BULLISH",
        "distance_pct": -1.0,
        "status": "ACTIVE",
        "detected_at": at.isoformat(),
        "invalidation_price": 98.5,
    }
    frame = {
        "last_bar_closed_at": at.isoformat(),
        "close": 100.0,
        "trend": "BULLISH",
        "regime": {"primary": "BULL_TREND", "secondary": {}, "reasons": {"1": "synthetic"}},
        "indicators": {"rsi": 61.25, "atr_pct": 0.012},
        "intraday_high": 101.5,
        "intraday_low": 98.0,
        "swings_oldest_first": {
            "1": {"at": at.isoformat(), "kind": "LOW", "label": "HL", "price": 98.0}
        },
        "valid_structure_events_oldest_first": {},
        "nearest_zones": {"1": zone},
        "nearest_liquidity": {"1": zone | {"kind": "EQUAL_HIGHS", "low": 102, "high": 102}},
    }
    side = {
        "stance": "SUPPORTIVE",
        "score": 72.5,
        "correlation": 0.8,
        "correlation_sample_size": 200,
        "btc_shock_detected": False,
        "features": {"beta": 1.2},
        "reasons": {"1": "synthetic"},
        "unavailable_inputs": {"1": "btc_dominance (no reliable source decided, D-036)"},
    }
    return {
        "blockers": [],
        "permitted": ["LONG"],
        "signals": [],
        "view": {
            "missing": {"1": "BTC dominance"},
            "timeframes": {tf: frame for tf in ("240", "60", "15", "5")},
            "btc_influence": {"LONG": side, "SHORT": side | {"stance": "OPPOSING", "score": 27.5}},
        },
    }


def scan(symbol: str, at: datetime) -> CoinScan:
    """ETH has a signal without approval, SOL a failed scan, the rest nothing."""
    if symbol == SOL:
        return CoinScan(
            symbol=symbol, as_of=at, finished_at=at, snapshot_id=None, error="synthetic failure"
        )
    s = None
    if symbol == ETH:
        s = signal(
            symbol=ETH, as_of=at, strategy="trend", strategy_version="1.0.0",
            entry_price=D(100), stop_loss=D(98), take_profits=(D(103), D(105), D(107)),
            risk={
                "stop_distance": D(2), "stop_distance_pct": 2.0, "stop_distance_atr": 1.5,
                "round_trip_cost_bps": 15.0, "round_trip_cost_r": 0.075,
                "reward_to_risk": (1.5, 2.5, 3.5),
            },
        )  # fmt: skip
    note = StrategyNote(
        strategy_id="trend",
        strategy_version="1.0.0",
        action=s.action if s else SignalAction.NO_TRADE,
        reason="synthetic",
        approved=False,
        signal=s,
    )
    return CoinScan.model_validate(
        {
            "symbol": symbol,
            "as_of": at,
            "finished_at": at,
            "snapshot_id": f"snap {symbol}",
            "price": 100.0,
            "regime": "BULL_TREND",
            "volatility_pct": 1.5,
            "btc": {"LONG": "SUPPORTIVE", "SHORT": "OPPOSING"},
            "btc_scores": {"LONG": 72.5, "SHORT": 27.5},
            "event_restriction": "NONE",
            "event_score": 10,
            "microstructure": "BUY_PRESSURE",
            "notes": (note,),
            "blockers": () if s else ("no strategy candidate in a permitted direction",),
        }
    )


def desk_trades(path: str, now: datetime) -> Desk:
    """Two closed positions (a win and a loss), one open, one entry order that waits."""
    d = Desk(CFG, AccountKind.STUDY, path, at=floor5(now) - timedelta(hours=30))
    history = {
        s: Bars.from_candles(bars(s, Timeframe.H1, floor5(now), 400, 100)) for s in (BTC, ETH, SOL)
    }

    def trade(pid: str, side: str, **over: Any) -> None:
        p = proposal(side, proposal_id=pid, created_at=d.now, strategy_id="trend",
                     strategy_version="1.0.0", **over)  # fmt: skip
        spec = instrument(p.symbol, retrieved_at=d.now - timedelta(hours=1))
        a = d.engine.submit(p, Evidence(instrument=spec, hourly=history, slippage_bps=D(1)), d.now)
        assert a.approved, a.rejection_reasons

    trade("won", "LONG")
    d.bar(100, 100, 100, 100)
    d.bar(100, 108, 100, 108)
    trade("lost", "SHORT", symbol=SOL)
    d.bar(100, 100, 100, 100, symbol=SOL)
    d.bar(100, 103, 100, 103, symbol=SOL)
    d.now = floor5(now) - 2 * M5
    trade("open", "LONG")
    d.bar(100, 100, 100, 100)
    d.bar(100, 101, 100, 101)
    trade("waits", "LONG", symbol=SOL, order_type="LIMIT")
    return d


def meeting(path: Path, at: datetime) -> None:
    """Two decisions: a disagreement with a veto, and an agreement."""
    risk = AgentRole.RISK_CONTRARIAN
    against = {"direction": "SHORT", "score": 60}
    veto = against | {"veto": True, "veto_reason": "synthetic veto"}
    script = by({(CallStage.INITIAL, risk): against, (CallStage.REVISED, risk): veto})
    with closing(connect(str(path))) as conn:
        for n, answers in enumerate((by({}), script)):
            t = at - timedelta(minutes=20 * (1 - n))  # one decision per coin per 15 minutes

            async def sleep(_: float) -> None:
                return None

            def clock(t: datetime = t) -> datetime:
                return t

            c = Committee(ai_cfg(), Scripted(answers), CommitteeRepository(conn), clock, sleep)
            s = make_snapshot(as_of=t, candidates=(signal(as_of=t),))
            asyncio.run(c.decide(s))


def watched(conn: sqlite3.Connection, now: datetime) -> None:
    """Two watched strategies: one with a result, one that has only just started."""
    repo, start = WatchRepository(conn), now - timedelta(days=3)
    w = next(w for w in watch.register(repo, CFG, start) if w.strategy_id == "drift")
    sim = Simulation(start, floor5(now), ending_balance=D("2010"), max_drawdown_pct=0.5)
    sim.trades = [
        trade(r, start + timedelta(hours=5 * n), strategy_id="drift", position_id=f"watched {n}")
        for n, r in enumerate((1.5, -1.0, 0.5))
    ]
    sim.equity = [EquityPoint(day=now.date(), equity=D("2010"), drawdown_pct=0.5)]
    period = {"start": w.started_at, "end": floor5(now), "judged_at": now, "evaluations": 9}
    repo.add_period(
        w,
        WatchPeriod.model_validate(
            {**period, "watch_id": w.watch_id, "missing_bars": 2, "errors": {"drift: X": 1},
             "code": "synthetic"}
        ),
        [],
    )  # fmt: skip
    figures = metrics.result(
        sim, CFG, run_id=w.watch_id, strategy=("drift", "1.0.0"), data_id="synthetic",
        code="synthetic", segment=BacktestSegment.FULL, limitations=(),
    )  # fmt: skip
    still = PaperRepository(conn).positions()[-1]
    repo.put_result(
        WatchResult(
            watch_id=w.watch_id, until=floor5(now), calculated_at=now, result=figures,
            trades=tuple(sim.trades), open_positions=(still,),
        )
    )  # fmt: skip


def build_world(path: Path, now: datetime) -> None:
    now = now.astimezone(UTC)
    at, last = now - timedelta(seconds=1), floor5(now)
    d = desk_trades(str(path), now)
    d.conn.close()
    with closing(connect(str(path))) as conn:
        market, live, memory = MarketRepository(conn), LiveRepository(conn), MemoryRepository(conn)
        for s in COINS:
            for tf, n in ((Timeframe.M5, 300), (Timeframe.M15, 100), (Timeframe.H1, 400)):
                market.upsert_candles(bars(s, tf, last, n, 100))
        minute = floor(now, 1)
        with live.together():
            for s in COINS:
                live.put(TICKER, s, at, ticker(s, at, "101.5").model_dump_json())
                live.put(MICRO, s, at, book(s, at).model_dump_json())
                live.add_scan(scan(s, last))
            for n, stage in enumerate(CandidateStage):
                live.add_candidate(
                    CandidateOutcome(
                        symbol=ETH, as_of=last, finished_at=last + timedelta(seconds=n),
                        snapshot_id=f"synthetic {n}", strategies=("momentum",),
                        setups=(f"synthetic {n}",), stage=stage, reasons=("synthetic reason",),
                    )
                )  # fmt: skip
            live.add_samples(
                [
                    MarketSample.model_validate(
                        {
                            "symbol": s,
                            "at": minute - k * timedelta(minutes=1),
                            "last_price": "101.5",
                            "state": "BALANCED",
                            "spread_bps": 1.25,
                            "imbalance": round(0.4 * math.sin(k / 9), 3),
                            "quality_score": 90,
                        }
                    )
                    for s in COINS
                    for k in range(1, 60)
                ]
            )
            for name in ("market", "scan"):
                live.beat(Heartbeat(component=name, at=at, started_at=at, details={"coins": 10}))
        news = EventRepository(conn)
        for fetches in healthy(at, [s.spec for s in enabled_sources(CFG.events)]).values():
            for f in fetches:
                news.log_fetch(f)
        seen = now - timedelta(hours=1)
        news.add_reports([macro(last + timedelta(hours=26), seen=seen),
                          report("Synthetic publication", at=seen)])  # fmt: skip
        for s in COINS:
            live.put(VIEW, s, last, json.dumps(look(last)))
        for n in range(3):
            r = record(now - timedelta(hours=9 - n), f"m{n}")
            memory.remember(r)
            memory.add_outcome(result(r, (1.2, -1.0, 0.4)[n]))
        r = record(now - timedelta(hours=5), "refused", kind="REJECTED")
        memory.remember(r)
        memory.add_outcome(result(r, 1.0, alternative=Alternative.AS_SIGNALLED))
        memory.add_review(
            review_of(
                proposal(proposal_id="open", created_at=at), at, SupervisorVerdict.REDUCE_RISK
            )
        )
        watched(conn, now)
        day = period_of(PeriodKind.DAILY, local_date(now, ZONE) - timedelta(days=1), ZONE)
        make(conn, CFG, day, now)
    meeting(path, now - timedelta(minutes=2))


def as_paper(conn: sqlite3.Connection) -> None:
    """Calls the account a PAPER account, which the database normally refuses: a real one
    needs every check, and these tests are about the reports."""
    conn.execute("DROP TRIGGER paper_account_kind")
    conn.execute("UPDATE paper_account SET kind='PAPER'")


def heal(conn: sqlite3.Connection, now: datetime) -> None:
    """Everything the watchdog looks at is fine at ``now``."""
    live = LiveRepository(conn)
    at = now - timedelta(seconds=1)
    details: dict[str, int | str | bool | None] = {"connects": 1, "disconnects": 0,
               "streams_fresh": True, "stale_count": 0, "stale_streams": None}  # fmt: skip
    live.beat(Heartbeat(component="market", at=at, started_at=at, details=details))
    live.beat(Heartbeat(component="rest", at=at, started_at=at, details={"reachable": True}))
    live.beat(Heartbeat(component="trading", at=at, started_at=at, details={"mode": "PAPER"}))
    good = scan(BTC, floor5(now)).model_copy(update={"symbol": SOL, "as_of": at})
    live.add_scan(good)


if __name__ == "__main__":
    target = Path(sys.argv[1])
    if target.exists():
        sys.exit(f"{target} exists already")
    build_world(target, utc_now())
