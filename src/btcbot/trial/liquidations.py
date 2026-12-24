"""Liquidations for the AI and the dashboard: the real ones that were heard, the estimated ones,
and whether the estimate agrees with what really happened. The two are never mixed."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Direction, Timeframe
from btcbot.core.time import floor
from btcbot.quant.series import Bars, FloatArray
from btcbot.storage.db import connect_read_only
from btcbot.storage.liquidation_repo import LiquidationRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.trial.clusters import HOUR, REACH, WIDTH, WINDOW, Estimates, load

BEFORE = WINDOW + timedelta(days=1)  # candles and open interest an estimate needs
HOURS = (1, 4, 24)
ENOUGH_HEARD = 0.95
LEAST_HEARD = 0.1  # a sum over less than this says nothing about the whole time
CHECK_DAYS = 30
CHECK_HOURS = 500  # of all coins together, both sides counted once
AGREES = 0.1

NOTE = (
    "LIQUIDATIONS. real_liquidations: positions that were really liquidated on Bybit, in USDT, as"
    " heard by this program; heard_pct says for how much of the time it listened, and unknown is"
    " not zero. estimated_liquidations: calculated from open interest with assumed leverages of"
    " 5, 10, 25 and 50 times. It is an estimate of where liquidations may lie, not a fact:"
    " [price, distance in %, share in % of all open positions on that side], largest first."
)


def real(r: LiquidationRepository, symbol: str, t: datetime) -> dict[str, Any] | None:
    """What was heard before ``t``; None if it hardly listened."""
    out: dict[str, Any] = {}
    for h in HOURS:
        a = t - timedelta(hours=h)
        share = r.heard_share(symbol, a, t)
        if share < LEAST_HEARD:
            continue
        found = r.between(symbol, a, t)
        row: dict[str, Any] = {
            "longs_usdt": round(sum(x.usdt for x in found if x.side is Direction.LONG)),
            "shorts_usdt": round(sum(x.usdt for x in found if x.side is Direction.SHORT)),
        }
        if share < ENOUGH_HEARD:
            row["heard_pct"] = round(share * 100)
        boxes: dict[int, list[float]] = {}
        for x in found:
            box = boxes.setdefault(int(np.floor(np.log(x.price) / WIDTH)), [0.0, 0.0])
            box[0] += x.usdt
            box[1] += x.usdt * x.price
        if boxes:
            usdt, value = max(boxes.values())
            row["most_near_price"] = float(f"{value / usdt:.5g}")
        out[f"last_{h}h"] = row
    return out or None


def estimated(e: Estimates, t: datetime, close: float, most: int = 3) -> dict[str, Any] | None:
    if e.at(t) is None:
        return None
    above, below = e.above(t, close, 3), e.below(t, close, 3)

    def rows(up: bool) -> list[list[float]]:
        return [
            [float(f"{c.price:.5g}"), round((c.price / close - 1) * 100, 2), round(c.share, 2)]
            for c in e.clusters(t, close, up, most)
        ]

    return {
        "shorts_above": rows(True),
        "longs_below": rows(False),
        "within_3_pct": {"shorts_above": round(above or 0, 2), "longs_below": round(below or 0, 2)},
    }


def past_text(e: Estimates, slow: Bars) -> str:
    """What the price did in the day after it ran through the largest estimated cluster, on
    closed 4H candles; and after all candles with an estimate, to compare with."""
    after: dict[str, list[float]] = {}
    step = Timeframe.H4.duration
    for i in range(1, len(slow) - 6):
        t, before = slow.close_time(i - 1), float(slow.close[i - 1])
        if slow.open_time[i] != t or slow.open_time[i + 6] != slow.open_time[i] + 6 * step:
            continue
        up, down = e.clusters(t, before, True), e.clusters(t, before, False)
        if e.at(t) is None:
            continue
        change = (float(slow.close[i + 6]) / float(slow.close[i]) - 1) * 100
        after.setdefault("every candle", []).append(change)
        for name, hit in (
            ("ran up through the largest cluster above", up and slow.high[i] >= up[0].price),
            ("ran down through the largest cluster below", down and slow.low[i] <= down[0].price),
        ):
            if hit:
                after.setdefault(name, []).append(change)
    return "\n".join(
        f"{name}: {len(x)} candles of 4H; the close 24 hours later was on average"
        f" {np.mean(x):+.2f}% away, and higher in {np.mean([y > 0 for y in x]):.0%} of the cases"
        for name, x in after.items()
    )


# ------------------------------------------------------ does the estimate agree
def _ranks(x: Sequence[float]) -> FloatArray:
    """Equal values share their average rank."""
    a = np.asarray(x, dtype=np.float64)
    _, where, count = np.unique(a, return_inverse=True, return_counts=True)
    last = np.cumsum(count)
    return np.asarray((last - (count - 1) / 2)[where], dtype=np.float64)


def _hours(
    e: Estimates, r: LiquidationRepository, m: MarketRepository, s: str, a: datetime, b: datetime
) -> dict[Direction, list[tuple[float, float, float]]]:
    """Per hour that was heard completely: really liquidated, estimated, and the move itself."""
    out: dict[Direction, list[tuple[float, float, float]]] = {
        Direction.LONG: [], Direction.SHORT: [],
    }  # fmt: skip
    candles = m.prices(s, Timeframe.H1, a, b)
    for t, (o, h, lo, _, _) in candles.items():
        if r.heard_share(s, t, t + HOUR) < ENOUGH_HEARD:
            continue
        swept = e.swept(t)
        if swept is None:
            continue
        sums = {Direction.LONG: 0.0, Direction.SHORT: 0.0}
        for x in r.between(s, t, t + HOUR):
            sums[x.side] += x.usdt
        out[Direction.LONG].append((sums[Direction.LONG], swept[0], float(1 - lo / o)))
        out[Direction.SHORT].append((sums[Direction.SHORT], swept[1], float(h / o - 1)))
    return out


def agreement(db: str, symbols: Sequence[str], now: datetime) -> dict[str, Any]:
    """Were more positions really liquidated in the hours in which the estimate says so? A big
    move liquidates more anyway, so its size is taken out: a rank correlation of the real and the
    estimated amounts, given the size of the move. 0 = the estimate adds nothing."""
    end = floor(now, HOUR)
    start = end - timedelta(days=CHECK_DAYS)
    hours, parts = 0, []
    with closing(connect_read_only(db)) as conn:
        m, r = MarketRepository(conn), LiquidationRepository(conn)
        for s in symbols:
            if not r.heard(s, start, end):
                continue
            found = _hours(load(m, s, start - BEFORE, end), r, m, s, start, end)
            hours += len(found[Direction.LONG])
            for rows in found.values():
                if len(rows) < 10:
                    continue
                ranks = [_ranks(x) for x in zip(*rows, strict=True)]
                if any(np.ptp(x) == 0 for x in ranks):
                    continue
                c = np.asarray(np.corrcoef(ranks))
                rest = (1 - c[0, 2] ** 2) * (1 - c[1, 2] ** 2)
                if rest > 1e-9:
                    parts.append((len(rows), (c[0, 1] - c[0, 2] * c[1, 2]) / np.sqrt(rest)))
    value = sum(n * x for n, x in parts) / sum(n for n, _ in parts) if parts else None
    if hours < CHECK_HOURS or value is None:
        verdict = "too early to say"
    elif value >= AGREES:
        verdict = "the estimate says something about where positions are really liquidated"
    else:
        verdict = "the estimate says nothing that the size of the move does not say already"
    return {
        "hours": hours,
        "needed_hours": CHECK_HOURS,
        "agreement": None if value is None else round(float(value), 3),
        "verdict": verdict,
    }


def state(db: str, cfg: AppConfig, symbols: Sequence[str], now: datetime) -> dict[str, Any]:
    """For the dashboard, at the last 5M close."""
    t = floor(now, Timeframe.M5.duration)
    coins: dict[str, Any] = {}
    with closing(connect_read_only(db)) as conn:
        m, r = MarketRepository(conn), LiquidationRepository(conn)
        for s in symbols:
            last = m.prices(s, Timeframe.M5, t - HOUR, t)
            close = float(last[max(last)][3]) if last else None
            e = load(m, s, t - BEFORE - timedelta(hours=3), t) if close else None
            coins[s] = {
                "close": close,
                "real": real(r, s, t),
                "estimated": estimated(e, t, close, 1) if e and close else None,
            }
    return {"as_of": t.isoformat(), "reach_pct": REACH, "coins": coins}
