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
from btcbot.contracts.common import Direction, SignalAction, Timeframe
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
from btcbot.contracts.trial import (
    METHOD,
    AskedBecause,
    Condition,
    Op,
    Pick,
    Playbook,
    Rule,
    RuleTest,
    TestedRule,
    Trend,
    TrialDecision,
    TrialEntry,
    TrialOutcome,
    YearTest,
)
from btcbot.contracts.trial import Side as TrialSide
from btcbot.contracts.watching import WatchedSignal, WatchPeriod, WatchResult
from btcbot.core.time import from_epoch_ms, local_date, to_epoch_ms, utc_now
from btcbot.events.registry import enabled_sources
from btcbot.quant.series import Bars
from btcbot.reporting.make import make
from btcbot.reporting.periods import period_of
from btcbot.risk.engine import Evidence
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.db import connect
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.live_repo import (
    AGREEMENT,
    LIQUIDATIONS,
    MICRO,
    PLAN,
    TICKER,
    VIEW,
    LiveRepository,
)
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.trial_repo import TrialRepository
from btcbot.storage.watch_repo import WatchRepository
from btcbot.trial import account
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
    repo.put_result(played(conn, now, sim, w.watch_id, "drift"))


def played(
    conn: sqlite3.Connection, now: datetime, sim: Simulation, name: str, strategy: str
) -> WatchResult:
    figures = metrics.result(
        sim, CFG, run_id=name, strategy=(strategy, "1.0.0"), data_id="synthetic",
        code="synthetic", segment=BacktestSegment.FULL, limitations=(),
    )  # fmt: skip
    still = PaperRepository(conn).positions()[-1]
    return WatchResult(
        watch_id=name, until=floor5(now), calculated_at=now, result=figures,
        trades=tuple(sim.trades), open_positions=(still,),
    )  # fmt: skip


def tried(conn: sqlite3.Connection, now: datetime) -> None:
    """The AI trial: two strategies, four decisions and the account of the AI alone."""
    repo, start = TrialRepository(conn), now - timedelta(days=2)
    trial, t = account.register(repo, CFG, start), floor(now, 30) - timedelta(hours=2)
    good = RuleTest(signals=60, trades=40, win_rate=0.45, average_r=0.12, profit_factor=1.2,
                    without_best_5=0.03, net_pnl=310.0, max_drawdown_pct=9.5,
                    years=(YearTest(year=2020, trades=0),
                           YearTest(year=2021, trades=22, average_r=0.2),
                           YearTest(year=2022, trades=18, average_r=0.02)))  # fmt: skip
    bad = RuleTest(signals=5, trades=4, win_rate=0.25, average_r=-0.4, net_pnl=-160.0)
    rules = [
        Rule.model_validate_json(
            json.dumps(
                {
                    "name": name, "trend": trend, "direction": side, "chart": "1H",
                    "conditions": [{"left": "close", "op": "crosses_above", "right": "ema(20)"},
                                   {"left": "rsi(14)", "op": "below", "right": "60"}],
                    "stop_atr": 2.0, "idea": "Synthetic idea, written by the test.",
                }
            )
        )
        for name, trend, side in (
            ("pullback-in-the-trend", "BULL", "LONG"), ("fade-the-top", "SIDEWAYS", "SHORT"),
        )
    ]  # fmt: skip
    up = (*rules[1].conditions, Condition(left="cycle_up", op=Op.BELOW, right="1"))
    repo.add_playbook(
        Playbook(
            playbook_id="trial-design-1", trial_id=trial.trial_id, number=1, made_at=start,
            model="claude-haiku-5-5", coins=tuple(COINS), design_from=start - timedelta(days=300),
            design_until=start - timedelta(days=45), unseen_until=start, rounds=3, chosen_round=2,
            summary="Synthetic: buy small dips while the trend is up, sell the edge of a range.",
            observations={ETH: {Trend.BULL: ("synthetic observation",), Trend.BEAR: ()}},
            rules=(
                TestedRule(rule=rules[0], design=good, unseen=bad, kept=True, why="it earned"),
                TestedRule(
                    rule=rules[1].model_copy(update={"conditions": up}), design=bad,
                    without_cycle=good, without_clusters=good, kept=False,
                    why="only 4 trades in the test",
                ),
            ),
            method=METHOD,
            tried=(
                TestedRule(
                    rule=rules[1].model_copy(update={"stop_atr": 3.0, "conditions": up}),
                    design=bad, without_cycle=good, kept=False, why="synthetic",
                ),
            ),
            design_together=good, unseen_together=bad,
        )
    )  # fmt: skip

    def choice(n: int, outcome: TrialOutcome, picks: tuple[Pick, ...] = (), **over: Any) -> None:
        at = t + timedelta(minutes=30 * n)
        said = signal(as_of=at, strategy_id="ai:pullback-in-the-trend")
        d = TrialDecision(
            decision_id=f"trial-decide-{n}", trial_id=trial.trial_id, playbook_id="trial-design-1",
            because=AskedBecause.SIGNAL if n else AskedBecause.LOOK, as_of=at,
            answered_at=at + timedelta(seconds=70), enters_at=at + M5, coins=(BTC, ETH),
            offered=(WatchedSignal(signal=said, btc=None),) if n else (), outcome=outcome,
            picks=picks, **over,
        )  # fmt: skip
        repo.add_decision(d)
        if outcome is TrialOutcome.TRADE and n == 1:
            made = signal(as_of=d.enters_at, strategy_id="ai:pullback-in-the-trend")
            repo.add_entries(d, [TrialEntry(decision_id=d.decision_id, signal=made, btc=None)])

    pick = Pick(
        symbol=ETH, direction=Direction.LONG, rule="pullback-in-the-trend", price=D(3000),
        stop_distance=D(30), confidence=64, reason="Synthetic: the dip ended above the average.",
        wrong_if="a 1H close below the average",
    )  # fmt: skip
    view = "Synthetic: Bitcoin is calm and ETHUSDT leads."
    choice(0, TrialOutcome.NO_TRADE, view=view)
    choice(1, TrialOutcome.TRADE, (pick,), view=view)
    refused = pick.model_copy(update={"rule": None, "rejected": "Synthetic: the move is over."})
    choice(2, TrialOutcome.REJECTED, (refused,), view=view)
    choice(3, TrialOutcome.UNAVAILABLE, problems=("synthetic outage",))
    sim = Simulation(start, floor5(now), ending_balance=D("2035"), max_drawdown_pct=1.5)
    sim.trades = [
        trade(r, start + timedelta(hours=9 * n), strategy_id="ai:own", position_id=f"tried {n}")
        for n, r in enumerate((-1.0, 1.5))
    ]
    sim.equity = [EquityPoint(day=now.date(), equity=D("2035"), drawdown_pct=0.5)]
    repo.put_result(trial.trial_id, TrialSide.AI, played(conn, now, sim, "tried", "ai-trial"))
    show_practice(conn, trial.trial_id, pick, now)
    heard = {"longs_usdt": 412000, "shorts_usdt": 98000, "most_near_price": 2978.0}
    show_plan(conn, now)
    show_liquidations(
        conn,
        now,
        {
            BTC: {"close": 60000.0, "real": None, "estimated": None},
            ETH: {
                "close": 3000.0,
                "real": {"last_4h": heard, "last_24h": {**heard, "heard_pct": 41}},
                "estimated": {
                    "shorts_above": [[3062.0, 2.07, 1.8]], "longs_below": [],
                    "within_3_pct": {"shorts_above": 2.4, "longs_below": 0.0},
                },
            },
        },
    )  # fmt: skip


def show_practice(conn: sqlite3.Connection, trial_id: str, pick: Pick, now: datetime) -> None:
    """Three moments on the practice account: a trade, one that failed a check, and no room."""
    repo, start = TrialRepository(conn, practice=True), floor5(now) - timedelta(hours=20)
    for n, (outcome, action) in enumerate(
        ((TrialOutcome.TRADE, "LONG"), (TrialOutcome.TRADE, "NO_TRADE"), (TrialOutcome.FULL, ""))
    ):
        at = start + timedelta(hours=4 * n)
        mine = pick.model_copy(
            update={"rule": None, "confidence": 35, "reason": "Synthetic: the best of a dull lot."}
        )
        d = TrialDecision(
            decision_id=f"trial-practice-{n}", trial_id=trial_id, playbook_id="trial-design-1",
            because=AskedBecause.LOOK, as_of=at, answered_at=at + timedelta(seconds=70),
            enters_at=at + M5, coins=(BTC, ETH), outcome=outcome,
            view="Synthetic: nothing stands out." if action else "",
            picks=(mine,) if action else (),
            problems=() if action else ("the most positions at the same time are open",),
        )  # fmt: skip
        repo.add_decision(d)
        if action == "LONG":
            said = signal(as_of=d.enters_at, strategy_id="ai:own")
        elif action:
            none = dict.fromkeys(("entry_price", "stop_loss", "risk", "setup_id"))
            why = {"evidence": ("BTC opposes: OPPOSING, score 25",), "take_profits": ()}
            said = signal(as_of=d.enters_at, strategy_id="ai:own").model_copy(
                update={"action": SignalAction.NO_TRADE, **none, **why}
            )
        else:
            continue
        repo.add_entries(d, [TrialEntry(decision_id=d.decision_id, signal=said, btc=None)])
    sim = Simulation(start, floor5(now), ending_balance=D("1950"), max_drawdown_pct=3.5)
    sim.trades = [trade(-1.0, start, strategy_id="ai:own", position_id="practised 0")]
    sim.equity = [EquityPoint(day=now.date(), equity=D("1950"), drawdown_pct=2.5)]
    repo.put_result(trial_id, TrialSide.PRACTICE, played(conn, now, sim, "practised", "practice"))


def show_plan(conn: sqlite3.Connection, now: datetime) -> None:
    """One strategy that lacks a little and one that lacks a lot."""

    def row(symbol: str, trend: str | None, *conditions: dict[str, Any]) -> dict[str, Any]:
        true = (trend == "BULL") + sum(bool(c["holds"]) for c in conditions)
        return {
            "strategy": "pullback-in-the-trend", "symbol": symbol, "direction": "LONG",
            "chart": "1H", "closes_at": (floor5(now) + timedelta(minutes=35)).isoformat(),
            "price": 3000.5, "trend": trend, "wanted_trend": "BULL", "conditions": conditions,
            "true": true, "of": 3,
        }  # fmt: skip

    def condition(text: str, holds: bool | None, left: float | None, right: float,
                  away: float | None = None, too_late: bool = False) -> dict[str, Any]:  # fmt: skip
        return {"text": text, "holds": holds, "left": left, "right": right,
                "is_price": away is not None, "away_pct": away, "too_late": too_late}  # fmt: skip

    volume = "volume_ratio(20) above 1.5"
    rows = [
        row(ETH, "BULL", condition("close above highest(20)", False, 3000.5, 3021.0, 0.683),
            condition(volume, True, 1.72, 1.5)),
        row(BTC, None, condition("close crosses above ema(20)", False, 60010.0, 59000.0, -1.683,
                                 True), condition(volume, None, None, 1.5)),
    ]  # fmt: skip
    plan = {
        "as_of": floor5(now).isoformat(), "next_look": (now + timedelta(hours=2)).isoformat(),
        "closed_coins": {BTC: "closed for new trades by news (synthetic)"}, "rows": rows,
        "playbook_id": "trial-design-1", "full": "",
    }  # fmt: skip
    LiveRepository(conn).put(PLAN, "", now, json.dumps(plan))


def show_liquidations(conn: sqlite3.Connection, now: datetime, coins: dict[str, Any]) -> None:
    views = LiveRepository(conn)
    state = {"as_of": floor5(now).isoformat(), "reach_pct": 10, "coins": coins}
    views.put(LIQUIDATIONS, "", now, json.dumps(state))
    check = {"hours": 37, "needed_hours": 500, "agreement": None, "verdict": "too early to say"}
    views.put(AGREEMENT, "", now, json.dumps(check))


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
            doing: dict[str, Any] = {"doing": "waiting for the next close", "problem": None}
            live.beat(Heartbeat(component="ai trial", at=at, started_at=at, details=doing))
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
        tried(conn, now)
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
