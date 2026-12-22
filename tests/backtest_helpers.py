"""A made-up market for the Phase 10 tests: flat at 100, with rows where a test needs them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from btcbot.backtest.market import Tape
from btcbot.backtest.signals import Idea
from btcbot.backtest.simulate import Simulation, simulate
from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Candle
from btcbot.contracts.research import BacktestTrade
from btcbot.contracts.trading import StrategySignal
from btcbot.data.resample import resample
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg

D = Decimal
M5 = timedelta(minutes=5)
DAY = timedelta(days=1)
T = datetime(2026, 6, 10, 12, tzinfo=UTC)
ETH, SOL = "ETHUSDT", "SOLUSDT"
Row = tuple[float, float, float, float]
FLAT: Row = (100, 100.1, 99.9, 100)
#: No costs and no assumed spread: results can be calculated by hand.
FREE = cfg(
    costs={"taker_fee_pct": 0, "maker_fee_pct": 0, "base_slippage_bps": 0},
    backtest={"spread_bps": 0, "impact_coefficient": 0},
    paper={"funding_reserve_pct": 0},
)
UP: tuple[Row, ...] = (  # through TP3, without touching a stop on the way
    (100, 102, 99.5, 102),
    (102, 104, 101.9, 104),
    (104, 105.5, 103.8, 105.5),
    (105.5, 108, 105.4, 107),
)
DOWN: tuple[Row, ...] = ((100, 100.5, 97, 98),)


def market(
    rows: Mapping[datetime, Sequence[Row]] | None = None,
    symbols: Sequence[str] = (ETH,),
    before: int = 14,
    after: int = 4,
    volume: str = "1000.5",
    without: Sequence[datetime] = (),
) -> MarketRepository:
    """5M and 1H bars from ``before`` days before T to ``after`` days after it."""
    special = {t + i * M5: r for t, rs in (rows or {}).items() for i, r in enumerate(rs)}
    repo, start = MarketRepository(connect(":memory:")), T - before * DAY
    for s in symbols:
        bars: list[Candle] = []
        for i in range((before + after) * 288):
            t = start + i * M5
            if t in without:
                continue
            v = volume if i % 2 else "1000.4"
            bars.append(
                candle(i, *special.get(t, FLAT), v, start=start).model_copy(update={"symbol": s})
            )
        repo.upsert_candles(bars)
        end = bars[-1].close_time
        repo.upsert_candles(resample(bars, Timeframe.H1, end, end))
    return repo


def idea(
    side: str = "LONG",
    at: datetime = T,
    symbol: str = ETH,
    setup: str | None = None,
    strategy: str = "trend",
    stop: float = 2,
    regime: str = "BULL_TREND",
) -> Idea:
    """Entry 100, stop 2 away, targets at 1.5, 2.5 and 3.5 times that."""
    s = 1 if side == "LONG" else -1
    r = D(str(stop))
    return Idea(
        StrategySignal.model_validate(
            {
                "strategy_id": strategy,
                "strategy_version": "0.1.0",
                "symbol": symbol,
                "as_of": at,
                "snapshot_id": "synthetic",
                "action": side,
                "regime": regime,
                "setup_id": setup or f"{strategy} {symbol} {at.isoformat()}",
                "entry_price": D(100),
                "stop_loss": 100 - s * r,
                "take_profits": tuple(100 + s * r * D(m) for m in ("1.5", "2.5", "3.5")),
                "invalidation": "synthetic",
                "risk": {
                    "stop_distance": r,
                    "stop_distance_pct": float(r),
                    "stop_distance_atr": 1.0,
                    "round_trip_cost_bps": 0.0,
                    "round_trip_cost_r": 0.0,
                    "reward_to_risk": (1.5, 2.5, 3.5),
                },
                "without": ("EVENT_RISK", "MICROSTRUCTURE"),
                "evidence": ("synthetic",),
            }
        ),
        None,
    )


def play(
    ideas: Sequence[Idea],
    repo: MarketRepository,
    c: Any = FREE,
    end: datetime | None = None,
    **kw: Any,
) -> Simulation:
    end = end or T + 4 * DAY
    return simulate(ideas, Tape(repo, c, end), c, (ETH, SOL), T - DAY, end, **kw)


def trade(r: float, at: datetime = T, hours: float = 1, **over: Any) -> BacktestTrade:
    """A closed trade that risked 10 USDT of 1,000 and made ``r`` times that."""
    net = D(str(r)) * 10
    base: dict[str, Any] = {
        "position_id": f"p{at.isoformat()}",
        "strategy_id": "trend",
        "strategy_version": "0.1.0",
        "symbol": ETH,
        "direction": "LONG",
        "regime": "BULL_TREND",
        "setup_id": "s",
        "signal_at": at,
        "opened_at": at,
        "closed_at": at + timedelta(hours=hours),
        "entry_price": D(100),
        "initial_stop": D(98),
        "quantity": D(5),
        "notional": D(500),
        "equity_before": D(1000),
        "risk_tier": "NORMAL",
        "limited_by": "risk",
        "exits": ("STOP",),
        "gross_pnl": net,
        "fees": D(0),
        "slippage": D(0),
        "funding": D(0),
        "net_pnl": net,
        "net_r": D(str(r)),
        "missing_funding": 0,
        "data_gaps": 0,
    }
    return BacktestTrade.model_validate({**base, **over})
