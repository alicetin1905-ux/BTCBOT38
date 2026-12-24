"""The candles and the state of the market as text for the AI. Read from the database by code;
nothing is estimated, and what is not known is said to be unknown.

Every table ends at a moment that the caller gives, and holds only candles closed by then.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import numpy as np

from btcbot.btc_influence.engine import BTC
from btcbot.committee.gather import event_risk
from btcbot.config.models import AppConfig
from btcbot.contracts.committee import canonical_json
from btcbot.contracts.common import Symbol, Timeframe
from btcbot.contracts.events import EventRiskAssessment
from btcbot.contracts.trial import Trend
from btcbot.core.time import floor
from btcbot.quant.analysis import Analysis, analyse
from btcbot.quant.series import Bars
from btcbot.regime.classifier import classify
from btcbot.storage.db import connect_read_only
from btcbot.storage.liquidation_repo import LiquidationRepository
from btcbot.storage.live_repo import MICRO, TICKER, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.trial import clusters, cycle, liquidations

H4, H1, M30, M5 = Timeframe.H4, Timeframe.H1, Timeframe.M30, Timeframe.M5
DAY = timedelta(days=1)
WEEK = timedelta(days=7)
#: Rows per question about one coin's history, and per coin of a live question. A question has
#: room for about 90 kB, so of the past the AI reads whole weeks and one stretch of 4H candles
#: from the middle of each phase of the halving cycle. Its strategies are tested on every candle.
READ_ROWS = {DAY: 180, H4: 420, H1: 360}
STRETCH = 150
LIVE_ROWS = {H4: 90, H1: 96, M30: 48, M5: 24}
_MONDAY = timedelta(days=4)  # 1 January 1970 was a Thursday
LETTER = {Trend.BULL: "U", Trend.BEAR: "D", Trend.SIDEWAYS: "S", None: "-"}
#: How far back is read live: the trend and the ATR need more than what is shown.
_READ = {H4: timedelta(days=60), H1: timedelta(days=60), M30: 2 * DAY, M5: DAY}
Row = tuple[datetime, float, float, float, float, float, str]


def short(x: float, digits: int = 5) -> str:
    """Without an exponent, so that 102345 stays readable."""
    if x == 0 or not np.isfinite(x):
        return "0"
    places = max(0, digits - 1 - int(np.floor(np.log10(abs(x)))))
    text = f"{x:.{places}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def table(title: str, step: timedelta, rows: Sequence[Row]) -> str:
    """Oldest first. A new line says when the first candle after a gap opens."""
    if not rows:
        return f"{title}: no candles are stored."
    average = float(np.mean([r[5] for r in rows])) or 1.0
    out = [f"{title}. First candle opens {rows[0][0]:%Y-%m-%d %H:%M} UTC."]
    due = rows[0][0]
    for t, o, h, lo, c, v, letter in rows:
        if t != due:
            out.append(f"gap; the next candle opens {t:%Y-%m-%d %H:%M}")
        numbers = " ".join(short(x) for x in (o, h, lo, c))
        out.append(f"{numbers} {v / average * 100:.0f}{f' {letter}' if letter else ''}")
        due = t + step
    return "\n".join(out)


def trends(a: Analysis, cfg: AppConfig, first: int = 0) -> list[Trend | None]:
    """The trend at the close of each 4H candle from ``first`` on; None while unknown."""
    out = []
    for i in range(first, len(a.bars)):
        r = classify(a, i, cfg.regime).regime
        out.append(None if r is None else Trend.of(r.primary))
    return out


def rows_of(
    b: Bars, last: int, letters: Sequence[Trend | None] | None = None, until: int | None = None
) -> list[Row]:
    """The ``last`` candles before index ``until``, or before the end."""
    until = len(b) if until is None else until
    first = max(0, until - last)
    return [
        (
            b.open_time[i], float(b.open[i]), float(b.high[i]), float(b.low[i]),
            float(b.close[i]), float(b.volume[i]), LETTER[letters[i]] if letters else "",
        )
        for i in range(first, until)
    ]  # fmt: skip


def longer(b: Bars, step: timedelta) -> list[Row]:
    """Whole UTC days, or weeks from Monday on, from 4H candles; one with a missing candle is
    left out."""
    by_time: dict[datetime, list[int]] = {}
    for i, t in enumerate(b.open_time):
        by_time.setdefault(floor(t - _MONDAY, step) + _MONDAY, []).append(i)
    return [
        (
            t, float(b.open[k[0]]), float(b.high[k].max()), float(b.low[k].min()),
            float(b.close[k[-1]]), float(b.volume[k].sum()), "",
        )
        for t, k in sorted(by_time.items())
        if len(k) == step // H4.duration
    ]  # fmt: skip


def behaviour(b: Bars, letters: Sequence[Trend | None], phase: bool | None = None) -> str:
    """How often each trend was there and what the price did in the day after, in numbers.
    ``phase``: only in the rising or the falling phases of the halving cycle."""
    inside = [phase is None or cycle.rising(b.close_time(i)) is phase for i in range(len(b))]
    out = []
    for trend in Trend:
        at = [i for i, x in enumerate(letters) if x is trend and inside[i]]
        starts = sum(1 for i in at if i == 0 or letters[i - 1] is not trend)
        if not at:
            out.append(f"{trend.value}: never")
            continue
        after = [(b.close[i + 6] / b.close[i] - 1) * 100 for i in at if i + 6 < len(b)]
        text = f"{trend.value}: {len(at)} candles in {starts} stretches"
        if after:
            text += (
                f"; the close 24 hours later was on average {np.mean(after):+.2f}% away,"
                f" with a spread of {np.std(after):.2f}%, and higher in"
                f" {np.mean([x > 0 for x in after]):.0%} of the cases"
            )
        out.append(text)
    return "\n".join(out)


def _bars(m: MarketRepository, s: str, tf: Timeframe, a: datetime, b: datetime) -> Bars | None:
    """Candles that open from ``a`` on and had closed at ``b``."""
    found = m.get_candles(s, tf, a, b - tf.duration + timedelta(milliseconds=1))
    return Bars.from_candles(found) if found else None


def history_text(db: str, cfg: AppConfig, symbol: Symbol, start: datetime, end: datetime) -> str:
    """One coin as the AI reads it before it writes strategies: nothing after ``end``."""
    with closing(connect_read_only(db)) as conn:
        m = MarketRepository(conn)
        slow, hours = _bars(m, symbol, H4, start, end), _bars(m, symbol, H1, start, end)
        estimates = clusters.load(m, symbol, start, end)
    if slow is None:
        return ""
    a = analyse(slow, cfg.quant, smc=False)
    letters = trends(a, cfg)
    newest = rows_of(slow, READ_ROWS[H4], letters)
    parts = [
        f"{symbol}, candles closed before {end:%Y-%m-%d %H:%M} UTC, from"
        f" {slow.open_time[0]:%Y-%m-%d} on. Columns: open high low close volume, where"
        " volume 100 is the average of its table. The last column of a 4H table is"
        " the trend at that close: U = BULL, D = BEAR,"
        " S = SIDEWAYS, - = not known yet.",
        f"THE HALVING CYCLE\n{CYCLE_NOTE}\nWhat {symbol} did in each phase:\n"
        + cycle.history_text(slow.close_time(0), end, lambda t: _close_at(slow, t)),
        f"THE TRENDS IN ALL {len(slow)} CANDLES OF 4H\n{behaviour(slow, letters)}",
        *(
            f"THE SAME, ONLY IN THE {cycle.name(up)} PHASES\n{behaviour(slow, letters, up)}"
            for up in (True, False)
        ),
        "ESTIMATED LIQUIDATIONS (calculated from open interest, not a fact), what the price did"
        " after a candle that\n"
        + (liquidations.past_text(estimates, slow) or "unknown: no open interest is stored"),
        table(f"{symbol} 1W, all weeks", WEEK, longer(slow, WEEK)),
        table(f"{symbol} 1D, the last ones", DAY, longer(slow, DAY)[-READ_ROWS[DAY] :]),
    ]
    for p in cycle.phases(slow.open_time[0], end):
        middle = slow.closed_by(p.start + (p.end - p.start) / 2) + STRETCH // 2
        old = rows_of(slow, STRETCH, letters, min(middle, len(slow)))
        if old and old[-1][0] < newest[0][0]:
            title = (
                f"{symbol} 4H, from the middle of the {cycle.name(p.rising)} phase of {p.start:%Y}"
            )
            parts.append(table(title, H4.duration, old))
    parts.append(table(f"{symbol} 4H, the last ones", H4.duration, newest))
    if hours is not None:
        title = f"{symbol} 1H, the last ones"
        parts.append(table(title, H1.duration, rows_of(hours, READ_ROWS[H1])))
    return "\n\n".join(parts)


CYCLE_NOTE = (
    "The idea of the owner of this experiment: Bitcoin rises from 500 days before a halving until"
    " 500 days after it, and falls in between. That happened three times, which can be chance. It"
    " says something about many months, never about the next trade."
)


def _close_at(b: Bars, t: datetime) -> float | None:
    k = b.closed_by(t)
    return float(b.close[k - 1]) if k else None


def cycle_text(m: MarketRepository, cfg: AppConfig, t: datetime) -> str:
    """The halving cycle at ``t``, with what Bitcoin did in the phases of which there are
    candles."""

    def close(at: datetime) -> float | None:
        found = _bars(m, BTC, H4, at - DAY, at)
        return float(found.close[-1]) if found else None

    start = datetime.combine(cfg.trial.history_from, time(), UTC)
    stored = m.open_times(BTC, H4, start, t - H4.duration)
    first = stored[0] + H4.duration if stored else t
    return "\n".join(
        x for x in (CYCLE_NOTE, cycle.now_text(t), cycle.history_text(first, t, close)) if x
    )


# ----------------------------------------------------------------------- live
@dataclass(frozen=True)
class Coin:
    """What code needs to know about a coin that was shown."""

    symbol: str
    close: Decimal
    atr: float  # 1H
    trend: Trend
    strength: float  # how far it moved in 24 hours, in its own daily range


@dataclass(frozen=True)
class Shown:
    coins: tuple[Coin, ...]  # with candles in the text; only these may be traded
    text: str


def _plain(x: Any) -> Any:
    return round(x, 4) if isinstance(x, float) else x


def _book(views: LiveRepository, symbol: str, t: datetime) -> dict[str, Any] | str:
    """The order book at the question, at most a minute old."""
    found = views.latest(MICRO).get(symbol)
    if found is None or found[0] < t - timedelta(minutes=1):
        return "unknown"
    m = found[1]
    keys = ("state", "spread_bps", "imbalance", "buy_sell_ratio", "est_slippage_bps")
    return {k: _plain(m.get(k)) for k in keys} | {
        "pressure": _plain(m.get("features", {}).get("pressure"))
    }


def _news(e: EventRiskAssessment) -> dict[str, Any]:
    return {
        "restriction": e.restriction.value,
        "score": e.score,
        "events": [c.title[:160] for c in e.contributions[:4]],
        "unavailable": list(e.unavailable[:4]),
    }


def live_text(
    db: str, cfg: AppConfig, symbols: Sequence[str], first: Sequence[str], t: datetime
) -> Shown:
    """The market at the close ``t``. ``first``: coins that are shown in any case. The others
    are ordered by how far they moved, up to ``coins_shown``. A coin with stale candles, or that
    news or a calendar closes for new trades, is not shown."""
    known: dict[str, tuple[Coin, dict[Timeframe, Bars], list[Trend | None], str]] = {}
    out: list[str] = []
    with closing(connect_read_only(db)) as conn:
        m, views = MarketRepository(conn), LiveRepository(conn)
        heard = LiquidationRepository(conn)
        for s in symbols:
            bars = {tf: _bars(m, s, tf, t - _READ[tf], t) for tf in LIVE_ROWS}
            fresh = {
                tf: b
                for tf, b in bars.items()
                if b is not None and t - b.close_time(len(b) - 1) < tf.duration
            }
            if len(fresh) < len(LIVE_ROWS):
                out.append(f"{s}: candles are missing, closed for new trades")
                continue
            slow, hour = analyse(fresh[H4], cfg.quant, smc=False), fresh[H1]
            letters = trends(slow, cfg, 0)
            atr = float(analyse(hour, cfg.quant, smc=False).indicators.get("atr")[-1])
            e = event_risk(conn, cfg, s, t)
            if letters[-1] is None or not np.isfinite(atr) or atr <= 0 or len(hour) < 25:
                out.append(f"{s}: too few candles to know the trend")
                continue
            if not e.entries_allowed:
                out.append(f"{s}: closed for new trades, event risk {e.restriction.value}")
                continue
            close = float(hour.close[-1])
            change = close - float(hour.close[-25])
            strength = change / (atr * 24**0.5)
            coin = Coin(s, fresh[M5].close_d[-1], atr, letters[-1], strength)
            ticker = views.latest(TICKER).get(s)
            estimates = clusters.load(m, s, t - liquidations.BEFORE, t)
            state = canonical_json(
                {
                    "trend": coin.trend.value,
                    "change_24h_pct": round(change / (close - change) * 100, 2),
                    "atr_1h_pct": round(atr / close * 100, 3),
                    "order_book": _book(views, s, t),
                    "news": _news(e),
                    "funding_rate": ticker[1].get("funding_rate") if ticker else None,
                    "real_liquidations": liquidations.real(heard, s, t) or "unknown",
                    "estimated_liquidations": liquidations.estimated(estimates, t, close)
                    or "unknown",
                }
            )
            known[s] = coin, fresh, letters, state
        cycle_now = cycle_text(m, cfg, t)
    order = sorted(known, key=lambda s: (s not in first, -abs(known[s][0].strength), s))
    shown = order[: max(cfg.trial.coins_shown, sum(s in known for s in first))]
    lines = [f"{s}: {known[s][3]}" for s in order]
    parts = [
        f"THE MARKET AT {t:%Y-%m-%d %H:%M} UTC\n" + "\n".join([*lines, *out]),
        liquidations.NOTE,
        f"THE HALVING CYCLE\n{cycle_now}",
        "CANDLES, oldest first. Columns: open high low close volume, where volume 100 is the"
        " average of its table. The last column of a 4H table is the trend: U, D or S.",
    ]
    for s in shown:
        _, bars_of, letters, _ = known[s]
        for tf, n in LIVE_ROWS.items():
            b = bars_of[tf]
            rows = rows_of(b, n, letters if tf is H4 else None)
            parts.append(table(f"{s} {_NAME[tf]}", tf.duration, rows))
    return Shown(tuple(known[s][0] for s in shown), "\n\n".join(parts))


_NAME: Mapping[Timeframe, str] = {H4: "4H", H1: "1H", M30: "30M", M5: "5M"}
