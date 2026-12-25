"""How close the strategies of the AI are to a signal, for the dashboard. Nothing decides with it.

A strategy speaks only when a candle of its chart closes. In between, this shows what it would say
if that candle closed now: the open candle is put together from its closed 5M candles, and then
the same conditions and the same trend are calculated as at a real close. At the close itself the
two are therefore equal (a test compares them). The volume of an open candle still grows.

What the AI will do on its own judgement cannot be known before it answers.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

from btcbot.committee.gather import event_risk
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Candle
from btcbot.contracts.trial import Op, Rule, Trend
from btcbot.core.time import floor
from btcbot.quant.analysis import analyse
from btcbot.quant.series import Bars
from btcbot.regime.classifier import classify
from btcbot.storage.db import connect_read_only
from btcbot.storage.market_repo import MarketRepository
from btcbot.strategies.context import Frame, last_frame
from btcbot.trial.clusters import Estimates, load
from btcbot.trial.language import Check, Estimated, Value, read_rule

M5, H4 = Timeframe.M5, Timeframe.H4
#: Words that are a price: only between two of these there is a distance.
PRICES = frozenset(
    {"open", "high", "low", "close", "sma", "ema", "highest", "lowest", "upper_band", "lower_band",
     "cluster_above", "cluster_below"}
)  # fmt: skip


def opened(t: datetime, tf: Timeframe) -> datetime:
    """The candle that is open just before ``t``; at a close that is the one that closes."""
    return floor(t - M5.duration, tf.duration)


def _so_far(five: Sequence[Candle], tf: Timeframe, t: datetime) -> Candle | None:
    """The open candle from its closed 5M candles; None if one of them is missing."""
    start = opened(t, tf)
    parts = [c for c in five if start <= c.open_time < t]
    if len(parts) != (t - start) // M5.duration:
        return None
    return parts[0].model_copy(
        update={
            "timeframe": tf,
            "high": max(c.high for c in parts),
            "low": min(c.low for c in parts),
            "close": parts[-1].close,
            "volume": sum(c.volume for c in parts),
            "turnover": None,
        }
    )


class _Coin:
    """One coin as if its open candles closed at ``t``."""

    def __init__(self, m: MarketRepository, cfg: AppConfig, symbol: str, t: datetime) -> None:
        self._m, self._cfg, self.symbol, self._t = m, cfg, symbol, t
        self._first = floor(t - timedelta(days=cfg.backtest.context_days), timedelta(days=1))
        self._five = m.get_candles(symbol, M5, opened(t, H4), t)
        self._frames: dict[tuple[Timeframe, bool], Frame | None] = {}
        self._estimates: Estimates | None = None

    def frame(self, tf: Timeframe, still_open: bool = True) -> Frame | None:
        """``still_open``: with the open candle; else the last one that had closed before it."""
        key = tf, still_open
        if key not in self._frames:
            self._frames[key] = self._frame(tf, still_open)
        return self._frames[key]

    def _frame(self, tf: Timeframe, still_open: bool) -> Frame | None:
        start = opened(self._t, tf)
        candles = self._m.get_candles(self.symbol, tf, self._first, start)
        if not candles or candles[-1].close_time != start:
            return None
        if still_open:
            now = _so_far(self._five, tf, self._t)
            if now is None:
                return None
            candles.append(now)
        a = analyse(Bars.from_candles(candles), self._cfg.quant, smc=False, structure=tf is H4)
        return last_frame(a)

    def trend(self, at_close: datetime) -> Trend | None:
        """The trend that counts at that close: with the open 4H candle only if it closes too."""
        f = self.frame(H4, still_open=at_close == floor(at_close, H4.duration))
        if f is None:
            return None
        found = classify(f.analysis, len(f.analysis.bars) - 1, self._cfg.regime).regime
        return None if found is None else Trend.of(found.primary)

    @property
    def estimates(self) -> Estimates:
        if self._estimates is None:
            self._estimates = load(self._m, self.symbol, self._first, self._t)
            self._estimates.until = self._t
        return self._estimates


def _condition(c: Check, f: Frame, e: Estimates | None) -> dict[str, Any]:
    left, right = c.left.at(f, 0, e), c.right.at(f, 0, e)
    holds = c.holds(f, e)
    price = all(isinstance(x, Value | Estimated) and x.word in PRICES for x in (c.left, c.right))
    side = None if left is None or right is None else left > right
    crossed = c.op in (Op.CROSSES_ABOVE, Op.CROSSES_BELOW)
    return {
        "text": c.text,
        "holds": holds,
        "left": left,
        "right": right,
        "is_price": price,
        # What the left side still has to move, in % of the price.
        "away_pct": round((right - left) / float(f.close[-1]) * 100, 3)
        if price and left is not None and right is not None
        else None,
        "too_late": crossed and holds is False and side is (c.op is Op.CROSSES_ABOVE),
    }


def _row(coin: _Coin, r: Rule, closes: datetime) -> dict[str, Any]:
    """One strategy on one coin. The trend counts as a condition."""
    f, trend = coin.frame(r.chart.timeframe), coin.trend(closes)
    checks = read_rule(r)
    e = coin.estimates if any(c.estimated for c in checks) else None
    found = [_condition(c, f, e) for c in checks] if f is not None else []
    return {
        "strategy": r.name,
        "symbol": coin.symbol,
        "direction": r.direction.value,
        "chart": r.chart.value,
        "closes_at": closes.isoformat(),
        "price": None if f is None else float(f.close[-1]),
        "trend": None if trend is None else trend.value,
        "wanted_trend": r.trend.value,
        "conditions": found,
        "true": (trend is r.trend) + sum(c["holds"] is True for c in found),
        "of": len(checks) + 1,
    }


def _nearest(row: dict[str, Any]) -> tuple[int, float, str, str]:
    """Fewest missing first, then the shortest way of the price."""
    ways = [abs(c["away_pct"]) for c in row["conditions"] if not c["holds"] and c["away_pct"]]
    return row["of"] - row["true"], max(ways, default=0.0), row["strategy"], row["symbol"]


def plan(
    db: str, cfg: AppConfig, rules: Sequence[Rule], symbols: Sequence[str], now: datetime
) -> dict[str, Any]:
    """At the last 5M close."""
    t = floor(now, M5.duration)
    look = timedelta(hours=cfg.trial.look_hours)
    rows: list[dict[str, Any]] = []
    closed: dict[str, str] = {}
    with closing(connect_read_only(db)) as conn:
        m = MarketRepository(conn)
        for s in symbols:
            e = event_risk(conn, cfg, s, t)
            if not e.entries_allowed:
                closed[s] = (
                    "closed for new trades by news or a calendar"
                    f" ({e.restriction.value.lower().replace('_', ' ')})"
                )
            coin = _Coin(m, cfg, s, t)
            for r in rules:
                tf = r.chart.timeframe
                rows.append(_row(coin, r, opened(t, tf) + tf.duration))
    return {
        "as_of": t.isoformat(),
        "next_look": (floor(t, look) + look).isoformat(),
        "closed_coins": closed,
        "rows": sorted(rows, key=_nearest),
    }
