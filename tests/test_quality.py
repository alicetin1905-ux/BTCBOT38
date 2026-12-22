from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Candle, QualityIssueKind
from btcbot.data.quality import (
    FreshnessMonitor,
    StreamOrderGuard,
    check_candle_series,
    find_gaps,
    is_aligned,
)

T = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
M5 = timedelta(minutes=5)


def bar(i: int) -> Candle:
    return Candle(
        symbol="BTCUSDT",
        source="bybit.archive",
        source_ts=T + (i + 1) * M5,
        ingest_ts=T,
        timeframe=Timeframe.M5,
        open_time=T + i * M5,
        open=Decimal(100),
        high=Decimal(101),
        low=Decimal(99),
        close=Decimal(100),
        volume=Decimal(1),
        turnover=Decimal(100),
        confirmed=True,
    )


def test_find_gaps_interior_and_edges() -> None:
    times = [T + i * M5 for i in (0, 1, 4, 5)]
    assert find_gaps(times, Timeframe.M5) == [(T + 2 * M5, T + 3 * M5)]
    assert find_gaps(times, Timeframe.M5, start=T - M5, end=T + 8 * M5) == [
        (T - M5, T - M5),
        (T + 2 * M5, T + 3 * M5),
        (T + 6 * M5, T + 7 * M5),
    ]
    assert find_gaps([], Timeframe.M5, start=T, end=T + 2 * M5) == [(T, T + M5)]
    assert find_gaps([], Timeframe.M5) == []


def test_find_gaps_ignores_bars_outside_window() -> None:
    times = [T + i * M5 for i in range(10)]
    assert find_gaps(times, Timeframe.M5, start=T + 2 * M5, end=T + 5 * M5) == []


def test_series_checks() -> None:
    bars = [bar(0), bar(1), bar(1), bar(3), bar(2)]
    kinds = [e.kind for e in check_candle_series(bars, T)]
    assert kinds.count(QualityIssueKind.DUPLICATE) == 1
    assert kinds.count(QualityIssueKind.OUT_OF_ORDER) == 1
    assert QualityIssueKind.GAP not in kinds  # bar 2 eventually arrived
    gap_events = check_candle_series([bar(0), bar(3)], T)
    assert [e.kind for e in gap_events] == [QualityIssueKind.GAP]
    assert gap_events[0].window_start == T + M5 and gap_events[0].window_end == T + 2 * M5


def test_series_requires_single_series() -> None:
    other = bar(1).model_copy(update={"symbol": "ETHUSDT"})
    with pytest.raises(ValueError, match="single symbol"):
        check_candle_series([bar(0), other], T)


def test_stream_order_guard() -> None:
    g = StreamOrderGuard()
    assert g.accept("tickers.BTCUSDT", T)
    assert g.accept("tickers.BTCUSDT", T)  # equal timestamps allowed
    assert not g.accept("tickers.BTCUSDT", T - timedelta(milliseconds=1))
    assert g.accept("tickers.ETHUSDT", T - timedelta(hours=1))  # independent streams


def test_freshness_fails_closed_and_expires() -> None:
    fm = FreshnessMonitor({"tickers": timedelta(seconds=30), "kline": timedelta(seconds=90)})
    streams = ["tickers.BTCUSDT", "kline.5.BTCUSDT"]
    assert not fm.all_fresh(streams, T)  # never received => stale
    fm.mark("tickers.BTCUSDT", T)
    fm.mark("kline.5.BTCUSDT", T)
    assert fm.all_fresh(streams, T + timedelta(seconds=30))
    stale = fm.stale(streams, T + timedelta(seconds=31))
    assert [s.stream for s in stale] == ["tickers.BTCUSDT"]
    events = fm.stale_events(streams, T + timedelta(seconds=91))
    assert {e.stream for e in events} == set(streams)
    assert all(e.severity.value == "CRITICAL" for e in events)


def test_freshness_ignores_older_marks_and_unknown_kind() -> None:
    fm = FreshnessMonitor({"tickers": timedelta(seconds=30)})
    fm.mark("tickers.BTCUSDT", T)
    fm.mark("tickers.BTCUSDT", T - timedelta(minutes=5))
    assert fm.last_update("tickers.BTCUSDT") == T
    with pytest.raises(KeyError):
        fm.stale(["orderbook.50.BTCUSDT"], T)
    with pytest.raises(ValueError):
        FreshnessMonitor({"tickers": timedelta(0)})


def test_alignment() -> None:
    assert is_aligned(T + 2 * M5, Timeframe.M5)
    assert not is_aligned(T + timedelta(minutes=7), Timeframe.M5)
