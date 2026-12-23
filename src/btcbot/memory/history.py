"""Fill the memory from a stored study: the same decisions, with everything they rested on.

The accounts of the study are simulated again. Their trades must equal the stored journal,
otherwise nothing is remembered: then code, data or settings are not those of the study.
Nothing after the development period is read, so the final test period stays closed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta

from btcbot.backtest.market import Tape
from btcbot.backtest.signals import Idea
from btcbot.backtest.simulate import simulate
from btcbot.backtest.study import StudyError
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Bias, Timeframe
from btcbot.contracts.memory import SetupFeatures
from btcbot.contracts.research import BacktestRun
from btcbot.contracts.trading import RiskApproval, TradeProposal
from btcbot.memory.alternatives import measure
from btcbot.memory.collect import Look, collect, results
from btcbot.quant.indicators import Indicators, compute
from btcbot.quant.series import Bars
from btcbot.quant.structure import StructureResult, analyse_structure
from btcbot.storage.backtest_repo import BacktestRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository


def source_of(run_id: str) -> str:
    return f"STUDY {run_id}"


class _Market:
    """Indicators of the bars that had closed at a moment."""

    def __init__(self, repo: MarketRepository, cfg: AppConfig, run: BacktestRun) -> None:
        self._repo, self._cfg, self._end = repo, cfg, run.period_end
        self._first = run.period_start - timedelta(days=cfg.backtest.context_days)
        self._bars: dict[tuple[str, Timeframe], tuple[Bars, Indicators]] = {}
        self._trend: dict[str, StructureResult] = {}  # 4H only: slow on many bars

    def bars(self, symbol: str, tf: Timeframe) -> tuple[Bars, Indicators]:
        key = (symbol, tf)
        if key not in self._bars:
            last = self._end - tf.duration + timedelta(milliseconds=1)
            candles = self._repo.get_candles(symbol, tf, self._first, last)
            if not candles:
                raise StudyError(f"no stored {symbol} {tf.value} candles")
            bars = Bars.from_candles(candles)
            self._bars[key] = bars, compute(bars, self._cfg.quant)
        return self._bars[key]

    def trend(self, symbol: str, at: datetime) -> Bias | None:
        bars, ind = self.bars(symbol, self._cfg.timeframes.regime)
        if symbol not in self._trend:
            self._trend[symbol] = analyse_structure(bars, ind, self._cfg.quant)
        i = bars.closed_by(at) - 1
        return self._trend[symbol].trend[i] if i >= 0 else None

    def look(self, ideas: Mapping[tuple[str, str, object], Idea]) -> Look:
        t = self._cfg.timeframes

        def features(p: TradeProposal) -> SetupFeatures:
            idea = ideas[(p.strategy_id, p.setup_id, p.created_at)]
            at = p.created_at

            def value(tf: Timeframe, name: str) -> float | None:
                bars, indicators = self.bars(p.symbol, tf)
                i = bars.closed_by(at) - 1
                return indicators.at(i).get(name) if i >= 0 else None

            risk = idea.signal.risk
            assert risk is not None
            return SetupFeatures(
                regime=idea.signal.regime,
                trend_4h=self.trend(p.symbol, at),
                rsi=value(t.momentum, "rsi"),
                relative_volume=value(t.momentum, "relative_volume"),
                atr_pct=value(t.trend, "atr_pct"),
                btc_score=idea.btc.score if idea.btc else None,
                room_r=risk.room_r,
                stop_atr=risk.stop_distance_atr,
            )

        return features


def _first_or_entered() -> Callable[[TradeProposal, RiskApproval], bool]:
    """A study offers a refused setup again every five minutes. The first refusal is kept, and
    the entry if there was one."""
    seen: set[str] = set()

    def wanted(p: TradeProposal, a: RiskApproval) -> bool:
        new = p.setup_id not in seen
        seen.add(p.setup_id)
        return new or a.approved

    return wanted


def remember_study(
    conn: sqlite3.Connection,
    cfg: AppConfig,
    run: BacktestRun,
    ideas: Mapping[str, Sequence[Idea]],
    say: Callable[[str], None] = lambda _: None,
) -> dict[str, int]:
    """``ideas``: the signals of the study, per strategy. Safe to repeat."""
    memory, backtests = MemoryRepository(conn), BacktestRepository(conn)
    prices, source = MarketRepository(conn), source_of(run.run_id)
    tape, market = Tape(prices, cfg, run.period_end), _Market(prices, cfg, run)
    counts = {"decisions": 0, "results": 0, "alternatives": 0}
    for s in run.strategies:
        mine = ideas[s.strategy_id]
        if any(not x.signal.take_profits for x in mine):
            say(f"{s.strategy_id}: not remembered, the trade memory needs three targets")
            continue
        look = market.look(
            {
                (x.signal.strategy_id, x.signal.setup_id or "", x.signal.as_of): x
                for x in mine
            }
        )  # fmt: skip
        found: list[tuple[int, int]] = []

        def keep(
            account: sqlite3.Connection, look: Look = look, found: list[tuple[int, int]] = found
        ) -> None:
            conn.execute("BEGIN")
            found.append(
                (
                    collect(account, memory, cfg, source, look, _first_or_entered()),
                    results(account, memory, source),
                )
            )

        try:
            sim = simulate(
                mine, tape, cfg, run.symbols, run.period_start, run.period_end, keep=keep
            )
            if sim.trades != backtests.journal(run.run_id, s.strategy_id):
                raise StudyError(f"the trades of {s.strategy_id} are not those of {run.run_id}")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        counts["decisions"] += found[0][0]
        counts["results"] += found[0][1]
        say(f"{s.strategy_id}: {found[0][0]} decisions, {len(sim.trades)} trades")
    records = [r for r in memory.records(run.data_end) if r.source == source]
    more = measure(records, memory.has, tape, cfg)
    conn.execute("BEGIN")
    for o in more:
        counts["alternatives"] += memory.add_outcome(o)
    conn.execute("COMMIT")
    return counts
