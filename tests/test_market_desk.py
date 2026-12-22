"""Phase 12: the process that follows the market, with invented streams and a clock."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from btcbot.contracts.analysis import LiveStress, MicrostructureAssessment
from btcbot.contracts.committee import MarketSnapshot
from btcbot.contracts.common import Timeframe
from btcbot.contracts.operations import CoinScan
from btcbot.core.logs import JsonFormatter, redact, setup
from btcbot.data.live import LiveMarketData, build_topics
from btcbot.microstructure.engine import MicrostructureEngine
from btcbot.orchestrator import desk as desks
from btcbot.orchestrator.desk import WARM_UP, MarketDesk, Upkeep, every, largest_notional
from btcbot.storage.db import connect
from btcbot.storage.live_repo import MICRO, TICKER, VIEW, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.tournament.scan import View, scan_coin
from tests.committee_helpers import make_snapshot
from tests.dashboard_helpers import CFG, bars, scan, ticker

START = datetime(2026, 12, 22, 10, 1, 30, tzinfo=UTC)
CLOSE = datetime(2026, 12, 22, 10, 5, tzinfo=UTC)
BTC, ETH, SOL = COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
SEC = timedelta(seconds=1)
M5 = Timeframe.M5


class Rig:
    """The desk with a clock that we turn, and a scanner that answers when we want."""

    def __init__(self) -> None:
        self.now = START
        self.conn = connect(":memory:")
        self.market, self.views = MarketRepository(self.conn), LiveRepository(self.conn)
        topics = build_topics(COINS, [M5], 50)
        engine = self.engine = MicrostructureEngine(CFG.microstructure, CFG.data, COINS)
        self.live = LiveMarketData(
            CFG.data, self.market, topics, clock=lambda: self.now, observer=engine
        )
        self.gate = asyncio.Event()
        self.gate.set()
        self.asked: list[tuple[str, datetime]] = []
        self.fail: str | None = None
        self.snapshots: dict[str, MarketSnapshot] = {}
        self.offered: list[MarketSnapshot] = []
        self.desk = MarketDesk(
            CFG, self.conn, COINS, self.live, engine, self.scan, lambda: self.now,
            self.offered.append,
        )  # fmt: skip

    async def scan(
        self, s: str, t: datetime, m: MicrostructureAssessment | None, b: LiveStress | None
    ) -> tuple[CoinScan, View | None, MarketSnapshot | None]:
        assert m is not None
        assert m.symbol == s
        self.asked.append((s, t))
        await self.gate.wait()
        if s == self.fail:
            raise RuntimeError("the pool broke")
        found = scan(s, t)
        return found, None if found.error else {"view": s}, self.snapshots.get(s)

    def prices(self, **price: str) -> None:
        for s in COINS:
            self.live.latest_ticker[s] = ticker(s, self.now, price.get(s[:3], "100"))

    def close_bars(self, at: datetime, coins: tuple[str, ...] = COINS) -> None:
        for s in coins:
            self.market.upsert_candles(bars(s, M5, at, 3, 100))

    async def tick(self, now: datetime) -> None:
        self.now = now
        self.desk.tick()
        for _ in range(3):  # let the scan start
            await asyncio.sleep(0)

    def count(self, table: str) -> int:
        return int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


# ---------------------------------------------------------- the last state
def test_the_last_state_replaces_and_the_history_grows() -> None:
    async def go() -> None:
        r = Rig()
        r.prices(BTC="101")
        await r.tick(START)
        assert r.views.latest(TICKER)[BTC][1]["last_price"] == "101"
        assert set(r.views.latest(MICRO)) == set(COINS)
        assert r.count("market_samples") == 0  # a minute has to be over
        r.prices(BTC="102")
        await r.tick(START + SEC)
        assert r.views.latest(TICKER)[BTC][1]["last_price"] == "101"  # every two seconds
        await r.tick(START + 2 * SEC)
        assert r.views.latest(TICKER)[BTC][1]["last_price"] == "102"
        for k in range(30, 95):
            r.prices(BTC=str(100 + k))
            await r.tick(START + k * SEC)
        samples = r.views.samples(START - timedelta(hours=1), START + timedelta(hours=1), BTC)
        assert [s.at.minute for s in samples] == [2, 3]  # one per minute, the first one stays
        assert samples[0].last_price == Decimal(130)
        assert r.count("latest_views") == 2 * len(COINS) + 1
        beat = r.views.beats()["market"]
        assert beat.at >= START + 93 * SEC
        assert beat.details["streams_fresh"] is False  # nothing was ever received

    asyncio.run(go())


def test_an_old_price_is_no_measurement() -> None:
    async def go() -> None:
        r = Rig()
        r.prices()
        await r.tick(START)
        r.live.latest_ticker[ETH] = ticker(ETH, START + 30 * SEC, "7")
        await r.tick(START + 31 * SEC)
        found = {s.symbol: s for s in r.views.samples(START, START + timedelta(hours=1))}
        assert found[ETH].last_price == 7
        assert found[BTC].last_price is None
        assert found[BTC].state.value == "DATA_UNAVAILABLE"

    asyncio.run(go())


def test_a_silent_stream_is_recorded_once() -> None:
    async def go() -> None:
        r = Rig()
        topics = [t for t in r.live.topics if not t.startswith("allLiq")]
        for k in range(0, 120, 2):
            for t in topics:
                if t != f"tickers.{ETH}" or k < 40 or k >= 100:
                    r.live.freshness.mark(t, START + k * SEC)
            await r.tick(START + k * SEC)
        rows = r.market.quality_events(100)
        assert [(e.kind.value, e.stream) for e in rows] == [("STALE", f"tickers.{ETH}")]

    asyncio.run(go())


def test_silence_right_after_the_start_is_no_fault() -> None:
    async def go() -> None:
        r = Rig()
        await r.tick(START + WARM_UP)
        assert r.market.quality_events(100) == []
        await r.tick(START + WARM_UP + 2 * SEC)
        assert len(r.market.quality_events(100)) > 0

    asyncio.run(go())


# ---------------------------------------------------------------- the scan
def test_every_close_is_judged_once_and_with_its_bars() -> None:
    async def go() -> None:
        r = Rig()
        r.prices()
        r.close_bars(CLOSE - M5.duration)
        await r.tick(START)
        assert r.asked == []  # the first judgement follows the next close
        await r.tick(CLOSE + SEC)
        assert r.asked == []  # the bars are not there yet
        r.close_bars(CLOSE, (BTC, ETH))
        await r.tick(CLOSE + 2 * SEC)
        assert r.asked == []
        r.close_bars(CLOSE, (SOL,))
        await r.tick(CLOSE + 3 * SEC)
        assert r.asked == [(s, CLOSE + 3 * SEC) for s in COINS]  # the same moment for all
        for k in range(4, 60):
            await r.tick(CLOSE + k * SEC)
        await r.desk.finish()
        assert len(r.asked) == 3
        assert r.desk.scans == 1
        assert set(r.views.newest_scans()) == set(COINS)
        assert set(r.views.latest(VIEW)) == {BTC, ETH}  # the scan of SOL fails
        assert r.views.newest_scans()[SOL].error == "synthetic failure"

    asyncio.run(go())


def test_a_bar_that_never_comes_does_not_stop_the_scan() -> None:
    async def go() -> None:
        r = Rig()
        wait = CFG.desk.bar_wait_seconds
        r.close_bars(CLOSE, (BTC, ETH))
        await r.tick(CLOSE + (wait - 1) * SEC)
        assert r.asked == []
        await r.tick(CLOSE + wait * SEC)
        assert len(r.asked) == 3

    asyncio.run(go())


def test_a_slow_scan_is_not_started_twice(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        r = Rig()
        r.gate.clear()
        for n in range(3):
            at = CLOSE + n * M5.duration
            r.close_bars(at)
            await r.tick(at + SEC)
        assert len(r.asked) == 3
        assert r.desk.skipped == 2
        r.gate.set()
        await r.desk.finish()
        at = CLOSE + 3 * M5.duration
        r.close_bars(at)
        await r.tick(at + SEC)
        await r.desk.finish()
        assert r.desk.scans == 2

    asyncio.run(go())
    assert "scan skipped: the previous one still runs" in caplog.text


def test_a_message_right_after_the_close_does_not_cost_the_scan() -> None:
    """The inputs belong to the moment of the scan, whatever arrives before it starts."""

    async def go() -> None:
        r = Rig()
        r.close_bars(CLOSE)
        r.now = CLOSE + SEC
        r.desk.tick()
        for s in COINS:  # received before the task gets its turn
            r.engine.on_lost("orderbook", s, r.now + timedelta(milliseconds=3))
        await asyncio.sleep(0)
        await r.desk.finish()
        assert r.asked == [(s, CLOSE + SEC) for s in COINS]
        assert r.desk.scans == 1

    asyncio.run(go())


def test_a_scan_without_inputs_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    async def go() -> None:
        r = Rig()
        r.close_bars(CLOSE)
        stress = r.engine.stress
        monkeypatch.setattr(r.engine, "stress", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):  # logged by ``every``
            await r.tick(CLOSE + SEC)
        assert r.asked == []
        monkeypatch.setattr(r.engine, "stress", stress)
        await r.tick(CLOSE + 2 * SEC)
        await r.desk.finish()
        assert r.asked == [(s, CLOSE + 2 * SEC) for s in COINS]

    asyncio.run(go())


def test_a_judgement_that_cannot_be_stored_is_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def go() -> None:
        r = Rig()
        add = LiveRepository.add_scan

        def full(self: LiveRepository, found: CoinScan) -> None:
            if found.symbol == BTC:
                raise sqlite3.OperationalError("database is locked")
            add(self, found)

        monkeypatch.setattr(LiveRepository, "add_scan", full)
        r.close_bars(CLOSE)
        await r.tick(CLOSE + SEC)
        await r.desk.finish()
        assert set(r.views.newest_scans()) == {ETH, SOL}
        assert r.desk.scans == 1

    asyncio.run(go())
    assert "database is locked" in caplog.text


def test_one_coin_that_breaks_does_not_stop_the_others() -> None:
    async def go() -> None:
        r = Rig()
        r.fail = BTC
        r.close_bars(CLOSE)
        await r.tick(CLOSE + SEC)
        await r.desk.finish()
        assert set(r.views.newest_scans()) == {ETH, SOL}

    asyncio.run(go())


def test_only_a_snapshot_with_a_candidate_goes_to_the_trading_loop() -> None:
    async def go() -> None:
        r = Rig()
        r.snapshots[ETH] = make_snapshot()
        r.close_bars(CLOSE)
        await r.tick(CLOSE + SEC)
        await r.desk.finish()
        assert r.offered == [r.snapshots[ETH]]

    asyncio.run(go())


def test_the_real_scan_of_a_coin_never_raises(tmp_path: Path) -> None:
    path = str(tmp_path / "desk.sqlite")
    with_bars = connect(path)
    MarketRepository(with_bars).upsert_candles(bars(ETH, M5, CLOSE, 300, 100))
    with_bars.close()
    found, view, snapshot = scan_coin(path, CFG, ETH, CLOSE + SEC)
    assert found.error is None
    assert found.candidates == ()
    assert found.blockers  # no context, no BTC, no order book: nothing may be traded
    assert view is not None
    json.dumps(view)
    assert snapshot is None  # no candidate, so nothing to decide
    broken, nothing, none = scan_coin(str(tmp_path / "none.sqlite"), CFG, ETH, CLOSE)
    assert broken.error is not None
    assert "OperationalError" in broken.error
    assert nothing is None
    assert none is None


# ----------------------------------------------------------------- upkeep
@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = connect(":memory:")
    yield c
    c.close()


def test_repair_asks_only_for_days_with_a_hole(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 22, 10, 2, tzinfo=UTC)
    market = MarketRepository(conn)
    market.upsert_candles(bars(ETH, M5, now, 1500, 100))
    hole = datetime(2026, 12, 21, 3, tzinfo=UTC)
    conn.execute(
        "DELETE FROM candles WHERE open_time_ms BETWEEN ? AND ?",
        (int(hole.timestamp()) * 1000, int((hole + timedelta(minutes=10)).timestamp()) * 1000),
    )
    asked = []

    async def archive(
        http: Any, url: str, repo: Any, symbol: str, days: list[date], tfs: Any, jobs: int
    ) -> list[Any]:
        asked.append((symbol, days))
        return []

    monkeypatch.setattr(desks, "backfill_archive", archive)
    u = Upkeep(CFG, conn, (ETH, SOL), lambda: now)
    asyncio.run(u.repair(rest_works=False))
    assert asked == [(ETH, [date(2026, 12, 21)])]  # SOL has no history: loaded by hand
    beat = LiveRepository(conn).beats()["repair"]
    assert beat.details == {"bars_added": 0, "holes_left": 1}


@pytest.mark.parametrize("answer", [True, False, None])
def test_the_first_repair_waits_until_rest_was_tried(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, answer: bool | None
) -> None:
    async def go() -> None:
        u = Upkeep(CFG, conn, (ETH,))
        asked: list[bool] = []

        async def instruments() -> bool:
            assert asked == []
            if answer is None:
                raise RuntimeError("planted")
            return answer

        async def repair(rest_works: bool) -> None:
            asked.append(rest_works)

        monkeypatch.setattr(u, "instruments", instruments)
        monkeypatch.setattr(u, "repair", repair)
        first = asyncio.create_task(u.fill_holes())
        await asyncio.sleep(0)
        assert asked == []
        with contextlib.suppress(RuntimeError):
            await u.specifications()
        await asyncio.wait_for(first, 1)
        assert asked == [bool(answer)]  # an error says nothing about REST: no guess

    asyncio.run(go())


def test_a_day_that_is_not_over_is_not_in_the_archive(conn: sqlite3.Connection) -> None:
    now = datetime(2026, 12, 22, 10, 2, tzinfo=UTC)
    MarketRepository(conn).upsert_candles(bars(ETH, M5, now - timedelta(hours=1), 1500, 100))
    assert Upkeep(CFG, conn, (ETH,), lambda: now)._days(ETH) == []


def test_repeated_work_goes_on_after_a_failure(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> int:
        stop, n = asyncio.Event(), 0

        async def work() -> None:
            nonlocal n
            n += 1
            if n == 1:
                raise RuntimeError("planted")
            if n == 3:
                stop.set()

        await asyncio.wait_for(every(0.001, stop, "test work", work), 5)
        return n

    assert asyncio.run(go()) == 3
    assert "test work failed" in caplog.text


def test_costs_are_measured_for_the_largest_position() -> None:
    assert largest_notional(CFG) == Decimal(2000)  # 20% margin of 2,000 USDT at 5x


# ------------------------------------------------------------------- logs
def test_logs_are_json_and_hide_secrets(capsys: pytest.CaptureFixture[str]) -> None:
    root = logging.getLogger()
    before, level = root.handlers[:], root.level
    try:
        setup("INFO")
        extra = {"coin": BTC, "api_key": "abc"}
        logging.getLogger("x").info("hello token=abc123", extra=extra)
        try:
            raise ValueError("Bearer abc.def")
        except ValueError:
            logging.getLogger("x").exception("failed")
    finally:
        root.handlers[:] = before
        root.setLevel(level)
    lines = [json.loads(x) for x in capsys.readouterr().err.splitlines()]
    assert lines[0]["message"] == "hello [hidden]"
    assert (lines[0]["coin"], lines[0]["api_key"], lines[0]["level"]) == (BTC, "[hidden]", "INFO")
    assert "ValueError" in lines[1]["error"]
    assert "abc.def" not in lines[1]["error"]
    assert redact("sk-ant-" + "a" * 20) == "[hidden]"
    assert isinstance(JsonFormatter(), logging.Formatter)
