"""Synthetic candle builders for the Phase 3 tests (clearly synthetic, test-only)."""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from btcbot.config.loader import load_config
from btcbot.config.models import QuantConfig, RegimeConfig
from btcbot.contracts import Candle
from btcbot.contracts.common import Timeframe

START = datetime(2026, 12, 1, tzinfo=UTC)
TICK = Decimal("0.1")


def _meta(ts: datetime) -> dict[str, object]:
    return {"source": "bybit.archive", "source_ts": ts, "ingest_ts": ts}


def quant_cfg(**overrides: object) -> QuantConfig:
    base = load_config().config.quant
    return base.model_copy(update=overrides) if overrides else base


def regime_cfg() -> RegimeConfig:
    return load_config().config.regime


def candle(
    i: int,
    o: float | str | Decimal,
    h: float | str | Decimal,
    lo: float | str | Decimal,
    c: float | str | Decimal,
    v: float | str | Decimal = "10",
    tf: Timeframe = Timeframe.M5,
    start: datetime = START,
) -> Candle:
    def d(x: float | str | Decimal) -> Decimal:
        return Decimal(str(x))

    vol = d(v)
    return Candle(
        symbol="BTCUSDT",
        timeframe=tf,
        open_time=start + i * tf.duration,
        open=d(o),
        high=d(h),
        low=d(lo),
        close=d(c),
        volume=vol,
        turnover=(vol * d(c)).quantize(Decimal("0.0001")),
        confirmed=True,
        **_meta(start + (i + 1) * tf.duration),
    )


def from_closes(closes: Sequence[float | str | Decimal], spread: str = "1") -> list[Candle]:
    """Bybit convention: open = previous close; high/low bound open and close."""
    out: list[Candle] = []
    prev = Decimal(str(closes[0]))
    for i, c in enumerate(closes):
        cd = Decimal(str(c))
        hi = max(prev, cd) + Decimal(spread)
        lo = min(prev, cd) - Decimal(spread)
        out.append(candle(i, prev, hi, lo, cd))
        prev = cd
    return out


def from_ohlc(rows: Sequence[tuple[float | str | Decimal, ...]]) -> list[Candle]:
    """Rows of (o, h, l, c) or (o, h, l, c, v)."""
    return [candle(i, *row) for i, row in enumerate(rows)]  # type: ignore[arg-type]


def random_walk(
    n: int, seed: int, start_price: str = "50000", tf: Timeframe = Timeframe.M5
) -> list[Candle]:
    """Seeded random walk in ticks with occasional volatility bursts."""
    rng = random.Random(seed)
    price = Decimal(start_price)
    out: list[Candle] = []
    for i in range(n):
        scale = 40 if rng.random() < 0.05 else 8
        close = max(Decimal("100"), price + rng.randint(-scale, scale) * 5 * TICK)
        hi = max(price, close) + rng.randint(0, scale) * TICK * 3
        lo = min(price, close) - rng.randint(0, scale) * TICK * 3
        vol = Decimal(rng.randint(0, 500)) / 10
        out.append(
            Candle(
                symbol="BTCUSDT",
                timeframe=tf,
                open_time=START + i * tf.duration,
                open=price,
                high=hi,
                low=lo,
                close=close,
                volume=vol,
                turnover=(vol * close).quantize(Decimal("0.0001")),
                confirmed=True,
                **_meta(START + (i + 1) * tf.duration),
            )
        )
        price = close
    return out


def shift(candles: Sequence[Candle], delta: timedelta) -> list[Candle]:
    return [
        c.model_copy(update={"open_time": c.open_time + delta, "source_ts": c.source_ts + delta})
        for c in candles
    ]
