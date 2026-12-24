"""Liquidations in the AI trial: the real ones that are kept, the open interest that is loaded, and
the estimated clusters. No real AI is ever asked."""

# ruff: noqa: F811 - the fixtures of test_trial
from __future__ import annotations

import asyncio
import json
import math
import random
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from btcbot.contracts.common import Direction, Timeframe
from btcbot.contracts.market import LiquidationEvent, OpenInterest
from btcbot.contracts.trial import METHOD, Condition, Op, RuleTest, Side
from btcbot.core.time import floor
from btcbot.data.ingest import IngestReport
from btcbot.data.live import LiveMarketData
from btcbot.data.rest_client import RestUnavailableError
from btcbot.orchestrator import desk as desks
from btcbot.orchestrator.desk import INTEREST_PIECE, Upkeep
from btcbot.orchestrator.liquidations import LiquidationLog
from btcbot.storage.db import connect
from btcbot.storage.liquidation_repo import LiquidationRepository
from btcbot.storage.live_repo import AGREEMENT, LIQUIDATIONS, LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.trial import clusters, liquidations
from btcbot.trial.account import register
from btcbot.trial.clusters import LAG, LEVERAGE, MARGIN, WINDOW, Estimates, load
from btcbot.trial.history import said, worth
from btcbot.trial.language import KNOWN, LanguageError, read, read_rule, without_clusters
from btcbot.trial.liquidations import agreement, estimated, real
from btcbot.trial.material import history_text, live_text
from btcbot.trial.strategist import Periods, design
from tests.backtest_helpers import ETH
from tests.test_trial import (  # noqa: F401 - fixtures
    CFG,
    DAY,
    HOUR,
    LAST,
    NOTES,
    chooses,
    conn,
    db,
    forget_after,
    here,
    known,
    looped,
    mind,
    minutes,
    quick,
    ready,
    rule,
    world,
    written,
)
from tests.test_watch import BTC

OFTEN = {"left": "close", "op": "above", "right": "ema(20)"}
CROSS = {"left": "close", "op": "crosses_above", "right": "ema(20)"}
NEAR = {"left": "liq_above(5)", "op": "above", "right": "0.2"}
MORE = {"left": "liq_above(5)", "op": "above", "right": "liq_below(5)"}


def interest(s: str, at: datetime, value: float) -> OpenInterest:
    return OpenInterest(
        symbol=s, source="bybit.rest", source_ts=at, ingest_ts=at, interval="1h",
        open_interest=str(round(value, 3)),
    )  # fmt: skip


def give_interest(c: sqlite3.Connection, first: datetime, last: datetime = LAST) -> None:
    """Made-up open interest of both coins, at every full hour."""
    for k, s in enumerate((BTC, ETH)):
        rng, x, t, rows = random.Random(k + 5), 50_000.0, first, []
        while t <= last:
            rows.append(interest(s, t, x))
            x *= 1 + rng.uniform(-0.02, 0.021)
            t += HOUR
        MarketRepository(c).save_open_interest(rows)


def event(s: str, side: str, price: float, at: datetime, size: float = 1) -> LiquidationEvent:
    return LiquidationEvent.model_validate(
        {"symbol": s, "source": "bybit.ws", "source_ts": at, "ingest_ts": at,
         "liquidated_side": side, "size": str(size), "bankruptcy_price": str(price)}
    )  # fmt: skip


@pytest.fixture
def full(db: str) -> str:
    with closing(connect(db)) as c:
        give_interest(c, LAST - 80 * DAY)
    return db


# ------------------------------------------------------------- what is really heard
class Then:
    def __init__(self) -> None:
        self.got: list[Any] = []

    def on_book(self, book: Any) -> bool:
        self.got.append("book")
        return False

    def on_trades(self, trades: Any) -> None:
        self.got.append("trades")

    def on_liquidations(self, events: Any) -> None:
        self.got.append(len(events))

    def on_lost(self, kind: str, symbol: str, at: datetime) -> None:
        self.got.append((kind, symbol))

    def on_disconnect(self) -> None:
        self.got.append("gone")


class At:
    def __init__(self, at: datetime) -> None:
        self.ingest_ts = at


def test_liquidations_are_kept_with_the_time_that_was_heard(conn: sqlite3.Connection) -> None:
    repo, then, t = LiquidationRepository(conn), Then(), LAST
    log = LiquidationLog(then, repo, (BTC, ETH))

    def book(s: float) -> None:
        assert log.on_book(At(t + timedelta(seconds=s))) is False  # type: ignore[arg-type]

    book(0)
    log.on_liquidations([event(ETH, "BUY", 100, t + timedelta(seconds=5), 3)])
    book(60)
    log.store()
    book(120)
    log.store()  # the same time goes on
    log.on_disconnect()
    book(300)  # 180 seconds later there is a connection again
    log.on_trades([At(t + timedelta(seconds=360))])  # type: ignore[list-item]
    log.on_lost("allLiquidation", ETH, t + timedelta(seconds=400))
    log.on_lost("publicTrade", BTC, t + timedelta(seconds=400))
    book(420)
    book(480)
    log.store()
    end = t + timedelta(seconds=480)

    def parts(s: str) -> list[tuple[float, float]]:
        return [
            ((a - t).total_seconds(), (b - t).total_seconds()) for a, b in repo.heard(s, t, end)
        ]

    assert parts(BTC) == [(0, 120), (300, 480)]
    assert parts(ETH) == [(0, 120), (300, 360), (420, 480)]
    assert repo.heard_share(BTC, t, end) == pytest.approx(300 / 480)
    (x,) = repo.between(ETH, t, end)
    assert (x.side, x.price, x.usdt) == (Direction.LONG, 100, 300)
    assert then.got[:3] == ["book", 1, "book"] and "gone" in then.got
    assert ("allLiquidation", ETH) in then.got and ("publicTrade", BTC) in then.got
    # The computer slept, and the first message after it is still of the old connection.
    book(500 + 3600)
    book(520 + 3600)
    log.store()
    late = t + timedelta(hours=2)
    assert repo.heard(BTC, end, late) == [
        (t + timedelta(seconds=4100), t + timedelta(seconds=4120))
    ]
    t, end = late, late
    # Seconds of quiet do not count when nothing was subscribed, but what came is kept.
    log.on_liquidations([event(BTC, "SELL", 50, t + timedelta(seconds=500))])
    book(600)
    log.store(subscribed=False)
    assert repo.heard_share(BTC, end, t + timedelta(seconds=600)) == 0
    assert repo.between(BTC, end, t + timedelta(seconds=600))[0].side is Direction.SHORT


def test_what_was_kept_cannot_be_changed(conn: sqlite3.Connection) -> None:
    LiquidationRepository(conn).add([event(ETH, "BUY", 100, LAST)], [])
    for sql in ("UPDATE liquidations SET price='1'", "DELETE FROM liquidations"):
        with pytest.raises(sqlite3.Error):
            conn.execute(sql)


def test_a_message_of_the_stream_ends_up_in_the_database(conn: sqlite3.Connection) -> None:
    repo = LiquidationRepository(conn)
    log = LiquidationLog(Then(), repo, (ETH,))
    live = LiveMarketData(CFG.data, MarketRepository(conn), [f"allLiquidation.{ETH}"], observer=log)
    ms = int(LAST.timestamp() * 1000)
    row = {"T": ms, "s": ETH, "S": "Sell", "v": "2.5", "p": "104"}
    live.handle(
        {"topic": f"allLiquidation.{ETH}", "type": "snapshot", "ts": ms, "data": [row]}, LAST
    )
    log.store()
    (x,) = repo.between(ETH, LAST, LAST + HOUR)
    assert (x.side, x.usdt) == (Direction.SHORT, 260)


def test_unknown_is_not_zero(conn: sqlite3.Connection) -> None:
    repo = LiquidationRepository(conn)
    assert real(repo, ETH, LAST) is None
    repo.add(
        [event(ETH, "BUY", 100, LAST - 30 * minutes(1), 10), event(ETH, "BUY", 90, LAST),
         event(ETH, "SELL", 120, LAST - 3 * HOUR, 1), event(ETH, "BUY", 100.1, LAST - 2 * HOUR, 5)],
        [(ETH, LAST - 6 * HOUR, LAST)],
    )  # fmt: skip
    found = real(repo, ETH, LAST)
    assert found is not None
    assert found["last_1h"] == {"longs_usdt": 1000, "shorts_usdt": 0, "most_near_price": 100}
    assert found["last_4h"]["longs_usdt"] == 1500 and found["last_4h"]["shorts_usdt"] == 120
    assert found["last_4h"]["most_near_price"] == 100.03
    assert "heard_pct" not in found["last_4h"] and found["last_24h"]["heard_pct"] == 25
    early = real(repo, ETH, LAST - 5 * HOUR)  # one hour of the last four and of the last day
    assert early is not None and set(early) == {"last_1h", "last_4h"}
    quiet = real(repo, ETH, LAST + HOUR)
    assert quiet is not None and "last_1h" not in quiet  # it did not listen in that hour


# --------------------------------------------------------------- the open interest
class Rest:
    """Open interest that exists from ``since`` on, also a value of this very hour."""

    def __init__(self, since: datetime, now: datetime) -> None:
        self.since, self.now, self.broken, self.bad = since, now, False, ""
        self.asked: list[tuple[datetime, datetime]] = []

    async def __aenter__(self) -> Rest:
        return self

    async def __aexit__(self, *_: object) -> None: ...

    async def open_interest(
        self, s: str, interval: str, a: datetime, b: datetime
    ) -> list[OpenInterest]:
        assert interval == "1h" and b - a <= INTEREST_PIECE
        if self.broken or s == self.bad:
            raise RestUnavailableError("planted")
        self.asked.append((a, b))
        t, out = max(floor(a, HOUR), self.since), []
        while t <= min(b, self.now):
            out.append(interest(s, t, 1000))
            t += HOUR
        return out


def upkeep(
    conn: sqlite3.Connection,
    rest: Rest,
    monkeypatch: pytest.MonkeyPatch,
    coins: tuple[str, ...] = (ETH,),
) -> Upkeep:
    async def nothing(*_: Any, **__: Any) -> IngestReport:
        return IngestReport()

    u = Upkeep(CFG, conn, coins, lambda: rest.now)
    u._rest_works = True
    u._rest_tried.set()
    monkeypatch.setattr(u, "_rest", lambda: rest)
    monkeypatch.setattr(desks, "recover_gaps_rest", nothing)
    monkeypatch.setattr(desks, "backfill_funding", nothing)
    return u


def test_open_interest_is_loaded_until_there_is_none_and_only_once(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    now, market = LAST + minutes(3), MarketRepository(conn)
    rest = Rest(LAST - 40 * DAY, now)
    u = upkeep(conn, rest, monkeypatch)
    told: list[str] = []
    assert asyncio.run(u.history(LAST - 70 * DAY, told.append))
    assert told[-1] == f"loading the open interest of {ETH}, coin 1 of 1"
    have = list(market.open_interest(ETH, "1h", LAST - 80 * DAY, LAST + DAY))
    # The value of this hour may still change, so it is not kept yet.
    assert (have[0], have[-1]) == (LAST - 40 * DAY, LAST - HOUR)
    assert len(have) == 40 * 24
    assert min(a for a, _ in rest.asked) >= LAST - 40 * DAY - 2 * INTEREST_PIECE
    before = len(rest.asked)
    asyncio.run(u.history(LAST - 70 * DAY))
    assert len(rest.asked) == before + 2  # only where there was nothing
    rest.broken = True
    conn.execute("DELETE FROM open_interest")
    assert asyncio.run(u.history(LAST - 70 * DAY))  # the strategies do not wait for it


def test_every_hour_the_new_value_is_added(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    market, rest = MarketRepository(conn), Rest(LAST - 90 * DAY, LAST + minutes(1))
    u = upkeep(conn, rest, monkeypatch)
    asyncio.run(u.interest())
    have = market.open_interest(ETH, "1h", LAST - 90 * DAY, LAST + DAY)
    assert min(have) <= LAST - WINDOW - LAG - DAY and max(have) == LAST - HOUR
    n = len(rest.asked)
    rest.now = LAST + minutes(50)
    asyncio.run(u.interest())
    assert len(rest.asked) == n  # nothing new to ask
    rest.now = LAST + HOUR + minutes(1)
    asyncio.run(u.interest())
    assert len(rest.asked) == n + 1
    assert max(market.open_interest(ETH, "1h", LAST - DAY, LAST + DAY)) == LAST
    rest.bad = BTC  # one coin that fails does not stop the next
    rest.now += HOUR
    asyncio.run(upkeep(conn, rest, monkeypatch, (BTC, ETH)).interest())
    assert LAST + HOUR in market.open_interest(ETH, "1h", LAST - DAY, LAST + DAY)
    # After a restart a hole is asked again.
    conn.execute(
        "DELETE FROM open_interest WHERE ts_ms=?", (int((LAST - 3 * DAY).timestamp()) * 1000,)
    )
    asyncio.run(upkeep(conn, rest, monkeypatch).interest())
    assert LAST - 3 * DAY in market.open_interest(ETH, "1h", LAST - 5 * DAY, LAST)


# --------------------------------------------------------------------- the estimate
N = int(WINDOW / HOUR) + 60


def flat(rise_at: int, by: float = 100.0, price: float = 100.0) -> dict[str, Any]:
    """A quiet price, and open interest of 1000 that rises once: at the end of hour rise_at-1."""
    oi = np.full(N, 1000.0)
    oi[rise_at:] += by
    return {
        "interest": oi, "high": np.full(N, price + 0.1), "low": np.full(N, price - 0.1),
        "price": np.full(N, price),
    }  # fmt: skip


def at(k: int) -> datetime:
    return LAST + k * HOUR


def test_another_assumption_is_another_method() -> None:
    """Strategies were tested with these numbers. Who changes one must raise METHOD, so that
    all strategies are written and tested again."""
    fixed = (
        METHOD, clusters.WINDOW, clusters.LAG, clusters.LEVERAGE.tolist(), clusters.MARGIN,
        clusters.REACH, clusters.WIDTH, clusters.MOST_MISSING,
    )  # fmt: skip
    assert fixed == (3, 14 * DAY, 2 * HOUR, [5, 10, 25, 50], 0.005, 10, 0.005, 0.02)


def test_new_positions_give_levels_at_both_sides() -> None:
    k = N - 20
    e = Estimates(LAST, **flat(k))
    lag = int(LAG / HOUR)
    x = e.at(at(k + lag - 1))
    assert x is not None and len(x.longs) == 0  # not known yet
    x = e.at(at(k + lag))
    assert x is not None
    assert x.longs.tolist() == pytest.approx(sorted(100 * (1 - 1 / LEVERAGE + MARGIN)))
    assert x.shorts.tolist() == pytest.approx(sorted(100 * (1 + 1 / LEVERAGE - MARGIN)))
    assert x.long_share.sum() == pytest.approx(100 * 100 / 1100)
    assert e.at(at(k + lag) + minutes(59)) is x  # the last full hour counts
    # 50x at 98.5 and 101.5, 25x at 96.5 and 103.5, 10x at 90.5 and 109.5.
    one = 100 * 25 / 1100
    t = at(k + lag)
    assert e.below(t, 100, 1) == 0 and e.below(t, 100, 2) == pytest.approx(one)
    assert e.above(t, 100, 4) == pytest.approx(2 * one)
    assert e.above(t, 100, 10) == pytest.approx(3 * one)
    assert [round(c.price, 6) for c in e.clusters(t, 100, True, 9)] == [101.5, 103.5, 109.5]
    assert e.clusters(t, 100, False)[0].price == pytest.approx(98.5)
    assert e.below(t, 98, 2) == pytest.approx(one)  # counted from the price now
    # Within the hour the price can pass a level before the candle that takes it away is there.
    assert e.clusters(t, 102, True)[0].price == pytest.approx(103.5)
    assert e.clusters(t, 98, False)[0].price == pytest.approx(96.5)


def test_a_touched_level_is_gone_and_closed_positions_shrink_all() -> None:
    k = N - 20
    raw = flat(k)
    raw["low"][k + 5] = 98.4
    raw["interest"][k + 8 :] *= 0.5
    e = Estimates(LAST, **raw)
    one = 100 * 25 / 1100
    assert e.below(at(k + 5), 100, 10) == pytest.approx(3 * one)
    swept = e.swept(at(k + 5))
    assert swept is not None and swept[0] == pytest.approx(one) and swept[1] == 0
    assert e.swept(at(k + 4)) == (0, 0)
    after = e.below(at(k + 6), 100, 10)
    assert after == pytest.approx(2 * one)
    assert e.above(at(k + 6), 100, 10) == pytest.approx(3 * one)
    # Half of all closed: half of the levels too, so their share of what is left is the same.
    x, y = e.at(at(k + 9)), e.at(at(k + 10))
    assert x is not None and y is not None
    assert y.long_share.sum() == pytest.approx(x.long_share.sum())
    raw["interest"][k + 8 :] = 550 + 300  # and then others came
    y = Estimates(LAST, **raw).at(at(k + 10))
    assert y is not None and y.long_share.sum() < x.long_share.sum()


def test_old_positions_and_missing_data() -> None:
    e = Estimates(LAST, **flat(30))
    first = int((WINDOW + LAG) / HOUR)
    assert e.at(at(first - 1)) is None and e.at(at(first)) is not None  # two weeks are needed
    last = 30 + first - 1
    a, b = e.at(at(last)), e.at(at(last + 1))
    assert a is not None and len(a.longs) and b is not None and not len(b.longs)
    for name, k, still in (
        ("interest", N - 10, True), ("interest", N - 2, False), ("low", N - 1, False),
    ):  # fmt: skip
        raw = flat(N - 20)
        raw[name][k] = np.nan
        assert (Estimates(LAST, **raw).at(at(N)) is not None) is still, (name, k)
    raw = flat(N - 20)
    raw["interest"][N - 40 : N - 25] = np.nan
    assert Estimates(LAST, **raw).at(at(N)) is None
    assert Estimates(LAST, *(np.zeros(0) for _ in range(4))).at(LAST) is None


def together(levels: Iterable[tuple[float, float]]) -> dict[float, float]:
    """Two hours can give the same level."""
    out: dict[float, float] = {}
    for p, w in levels:
        out[round(p, 6)] = out.get(round(p, 6), 0) + w
    return out


def by_hand(m: MarketRepository, s: str, t: datetime) -> tuple[dict[float, float], ...]:
    """The rules of the module, written out one position at a time."""
    oi = m.open_interest(s, "1h", t - 30 * DAY, t)
    bars = m.prices(s, Timeframe.H1, t - 30 * DAY, t)
    newest = t - LAG
    longs: dict[float, float] = {}
    shorts: dict[float, float] = {}
    k = newest - WINDOW + HOUR
    while k <= newest:
        new = oi[k] - oi[k - HOUR]
        if new > 0:
            _, h, lo, c, _ = map(float, bars[k - HOUR])
            entry, size, j = (h + lo + c) / 3, new / 4, k + HOUR
            while j <= newest:
                size *= min(1, oi[j] / oi[j - HOUR])
                j += HOUR
            later = [bars[k + i * HOUR] for i in range(int((t - k) / HOUR))]
            for lev in (5, 10, 25, 50):
                down, up = entry * (1 - 1 / lev + 0.005), entry * (1 + 1 / lev - 0.005)
                if all(float(b[2]) > down for b in later):
                    longs[down] = longs.get(down, 0) + size / oi[newest] * 100
                if all(float(b[1]) < up for b in later):
                    shorts[up] = shorts.get(up, 0) + size / oi[newest] * 100
        k += HOUR
    return longs, shorts


def test_the_quick_calculation_equals_the_slow_one(full: str) -> None:
    with closing(connect(full)) as c:
        m = MarketRepository(c)
        e = load(m, ETH, LAST - 40 * DAY, LAST)
        for days in (0, 3.25, 11):
            t = LAST - days * DAY
            x, (longs, shorts) = e.at(t), by_hand(m, ETH, t)
            assert x is not None and len(longs) > 30 and len(shorts) > 30
            for p, w, slow in (
                (x.longs, x.long_share, longs), (x.shorts, x.short_share, shorts),
            ):  # fmt: skip
                assert p.tolist() == sorted(p)
                quickly = together(zip(p.tolist(), w.tolist(), strict=True))
                assert quickly == pytest.approx(together(slow.items()))


def test_no_later_value_and_no_older_one_changes_an_estimate(full: str) -> None:
    """The same with everything after the moment gone, and with only what is live behind it."""
    t = LAST - 5 * DAY
    ms = 1000

    def seen(c: sqlite3.Connection, start: datetime, end: datetime) -> Any:
        x = load(MarketRepository(c), ETH, start, end).at(t)
        assert x is not None
        return [v.tolist() for v in (x.longs, x.long_share, x.shorts, x.short_share)]

    with closing(connect(full)) as c:
        before = seen(c, LAST - 60 * DAY, LAST)
        assert seen(c, t - liquidations.BEFORE, t) == before
        # Other values from one hour before the moment on: a value counts after two hours.
        c.execute(
            "UPDATE open_interest SET open_interest='7' WHERE ts_ms>=?",
            (int((t - HOUR).timestamp()) * ms,),
        )
        forget_after(c, t)
        assert seen(c, LAST - 60 * DAY, LAST) == before
        c.execute(
            "UPDATE open_interest SET open_interest='7' WHERE ts_ms>=?",
            (int((t - LAG).timestamp()) * ms,),
        )
        assert seen(c, LAST - 60 * DAY, LAST) != before


# --------------------------------------------------------------------- the language
@pytest.mark.parametrize(
    "side", ["liq_above", "liq_above(0)", "liq_below(11)", "cluster_above(5)", "liq_side(3)"]
)
def test_words_of_the_estimate_that_do_not_exist(side: str) -> None:
    with pytest.raises(LanguageError):
        read(Condition(left=side, op=Op.ABOVE, right="1"))


def test_a_strategy_needs_something_that_is_not_an_estimate() -> None:
    swept = {"left": "high", "op": "above", "right": "cluster_above@1"}
    up = {"left": "cycle_up", "op": "above", "right": "0"}
    for alone in ([NEAR], [swept, MORE], [swept, up]):
        with pytest.raises(LanguageError, match="only candles"):
            read_rule(rule("one", conditions=alone))
    r = rule("one", conditions=[swept, CROSS, up])
    read_rule(r)
    twin = without_clusters(r)
    assert twin is not None
    assert [c.left for c in twin.conditions] == ["close", "cycle_up", KNOWN]
    read_rule(twin)
    assert without_clusters(rule("one")) is None


def test_strategies_use_the_estimate_where_it_is_known(full: str) -> None:
    how = {"trend": "SIDEWAYS", "chart": "1H"}
    near = rule("near", **how, conditions=[OFTEN, MORE])
    twin = without_clusters(near)
    assert twin is not None
    rules = [
        rule("all", **how, conditions=[OFTEN]), near, twin.model_copy(update={"name": "twin"}),
        rule("swept", **how, conditions=[OFTEN,
             {"left": "high", "op": "above", "right": "cluster_above@1"}]),
    ]  # fmt: skip
    a, cut = LAST - 30 * DAY, LAST - 12 * DAY
    with closing(connect(full)) as c:  # open interest exists only later than the candles
        c.execute(
            "DELETE FROM open_interest WHERE ts_ms<?",
            (int((cut - WINDOW).timestamp()) * 1000,),
        )
        found = said(full, CFG, rules, 1, (BTC, ETH), a, LAST)
        spoke = {k: [(x.signal.symbol, x.signal.as_of) for x in v] for k, v in found.items()}
        m = MarketRepository(c)
        of = {s: load(m, s, a - 30 * DAY, LAST) for s in (BTC, ETH)}
        closes = {s: m.prices(s, Timeframe.H1, a - 30 * DAY, LAST) for s in (BTC, ETH)}

    def close(s: str, t: datetime) -> float:
        return float(closes[s][t - HOUR][3])

    there = [(s, t) for s, t in spoke["all"] if of[s].at(t) is not None]
    assert 0 < len(there) < len(spoke["all"])
    assert spoke["twin"] == there
    right = [
        (s, t) for s, t in there
        if (of[s].above(t, close(s, t), 5) or 0) > (of[s].below(t, close(s, t), 5) or 0)
    ]  # fmt: skip
    assert spoke["near"] == right and 0 < len(right) < len(there)
    assert spoke["swept"]
    for s, t in spoke["swept"]:
        (top,) = of[s].clusters(t - HOUR, close(s, t - HOUR), True)
        assert float(closes[s][t - HOUR][1]) > top.price


def test_live_and_test_see_the_same_estimate(full: str) -> None:
    r = rule("near", trend="SIDEWAYS", chart="1H", conditions=[OFTEN, MORE])
    then = said(full, CFG, [r], 1, (BTC, ETH), LAST - 4 * DAY, LAST)["near"]
    assert then
    t = then[-1].signal.as_of
    with closing(connect(full)) as c:
        forget_after(c, t)
        c.execute(
            "DELETE FROM open_interest WHERE ts_ms>=?",
            (int((floor(t, HOUR) - HOUR).timestamp()) * 1000,),
        )
    now = said(full, CFG, [r], 1, (BTC, ETH), t - minutes(5), t, live=True)["near"]
    assert [(x.signal.symbol, x.signal.stop_loss) for x in now] == [
        (x.signal.symbol, x.signal.stop_loss) for x in then if x.signal.as_of == t
    ]


# -------------------------------------------------------------------- the strategist
def test_it_has_to_help() -> None:
    good = RuleTest(signals=50, trades=40, average_r=0.2, without_best_5=0.1)
    less = good.model_copy(update={"average_r": 0.1})
    assert worth(CFG, good, None, less) == ""
    assert "estimated liquidations did not help" in worth(CFG, good, less, good)
    assert "cycle did not help" in worth(CFG, good, good, less)


def test_a_strategy_is_also_tested_without_the_estimate(
    full: str, conn: sqlite3.Connection, quick: Any
) -> None:
    how = {"trend": "SIDEWAYS", "chart": "1H"}
    rules = [rule("plain", **how), rule("always", **how, conditions=[
        CROSS, {"left": "liq_above(10)", "op": "above", "right": "-1"}])]  # fmt: skip
    asked: list[Any] = []

    def script(r: Any) -> Any:
        asked.append(r)
        return NOTES if "bull" in json.dumps(r.schema) else written(rules)

    trial = register(ready(full, conn, chooses(), LAST).repo, CFG, LAST)
    book = asyncio.run(design(mind(conn, script), here, full, CFG, trial, 2))
    tested = {x.rule.name: x for x in (*book.rules, *book.tried)}
    assert tested["plain"].without_clusters is None
    with_ = tested["always"]
    assert with_.without_clusters is not None and with_.design.trades > 0
    assert with_.without_clusters == with_.design  # always true: it adds nothing
    assert not with_.kept
    text = "".join(str(r) for r in asked)
    assert "average_r_without_the_estimated_liquidations" in text
    assert "ran up through the largest cluster above" in text


# ------------------------------------------------------------------------- material
def test_the_ai_sees_both_and_which_is_which(full: str, conn: sqlite3.Connection) -> None:
    t = LAST - DAY
    LiquidationRepository(conn).add(
        [event(ETH, "BUY", 100, t - minutes(9), 7), event(ETH, "BUY", 100, t, 5000)],
        [(ETH, t - 2 * HOUR, LAST)],
    )
    text = live_text(full, CFG, (BTC, ETH), (), t).text
    assert liquidations.NOTE in text and "not a fact" in text
    rows = {
        line.split(":", 1)[0]: json.loads(line.split(":", 1)[1])
        for line in text.splitlines() if line.startswith((f"{BTC}: ", f"{ETH}: "))
    }  # fmt: skip
    assert rows[BTC]["real_liquidations"] == "unknown"
    assert rows[ETH]["real_liquidations"]["last_1h"]["longs_usdt"] == 700  # nothing after it
    e = load(MarketRepository(conn), ETH, t - 30 * DAY, t)
    close = float(MarketRepository(conn).prices(ETH, Timeframe.H1, t - HOUR, t)[t - HOUR][3])
    assert rows[ETH]["estimated_liquidations"] == estimated(e, t, close)
    assert rows[ETH]["estimated_liquidations"]["longs_below"][0][1] < 0
    conn.execute("DELETE FROM open_interest")
    text = live_text(full, CFG, (BTC, ETH), (), t).text
    assert '"estimated_liquidations":"unknown"' in text


def test_the_ai_reads_what_followed_a_run_through_a_cluster(full: str, tmp_path: Path) -> None:
    p = Periods.until(LAST, CFG)
    text = history_text(full, CFG, ETH, p.read, p.unseen)
    assert "ran up through the largest cluster above: " in text and "every candle: " in text
    with closing(connect(full)) as c:
        c.execute(
            "UPDATE open_interest SET open_interest='7' WHERE ts_ms>=?",
            (int(p.unseen.timestamp()) * 1000,),
        )
        assert history_text(full, CFG, ETH, p.read, p.unseen) == text
        c.execute("DELETE FROM open_interest")
    assert "unknown: no open interest" in history_text(full, CFG, ETH, p.read, p.unseen)


# ------------------------------------------------------- does the estimate agree
def heard(c: sqlite3.Connection, share: Any) -> None:
    """Real liquidations of the last 25 days, made from the estimate or not."""
    m, repo, a = MarketRepository(c), LiquidationRepository(c), LAST - 25 * DAY
    for s in (BTC, ETH):
        e, rows = load(m, s, a - 20 * DAY, LAST), []
        for k in range(25 * 24):
            t = a + k * HOUR
            longs, shorts = e.swept(t) or (0, 0)
            for side, x in (("BUY", longs), ("SELL", shorts)):
                if size := share(x):
                    rows.append(event(s, side, 100, t + minutes(20), size))
        repo.add(rows, [(s, a, LAST)])


def test_the_estimate_is_compared_with_what_really_happened(full: str) -> None:
    assert agreement(full, (BTC, ETH), LAST) == {
        "hours": 0, "needed_hours": 500, "agreement": None, "verdict": "too early to say",
    }  # fmt: skip
    with closing(connect(full)) as c:
        heard(c, lambda x: round(x, 3))
    good = agreement(full, (BTC, ETH), LAST)
    assert good["hours"] == 2 * 25 * 24 and good["agreement"] > 0.9
    assert "says something" in good["verdict"]


def test_an_estimate_that_says_nothing_is_called_that(full: str) -> None:
    rng = random.Random(3)
    with closing(connect(full)) as c:
        heard(c, lambda _: round(rng.uniform(0, 5), 3))
    found = agreement(full, (BTC, ETH), LAST)
    assert abs(found["agreement"]) < 0.1 and "says nothing" in found["verdict"]


def test_only_the_size_of_the_move_is_no_agreement(
    full: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both follow the move, each with its own noise: without the move nothing is left."""
    rng = random.Random(4)
    rows = []
    for _ in range(600):
        move = rng.uniform(0, 3)
        rows.append((move + rng.gauss(0, 0.5), move + rng.gauss(0, 0.5), move))
    monkeypatch.setattr(
        liquidations, "_hours", lambda *_: {Direction.LONG: rows, Direction.SHORT: rows}
    )
    with closing(connect(full)) as c:
        LiquidationRepository(c).add([], [(ETH, LAST - DAY, LAST)])
    found = agreement(full, (ETH,), LAST)
    assert np.corrcoef([r[0] for r in rows], [r[1] for r in rows])[0, 1] > 0.7
    assert abs(found["agreement"]) < 0.1


@pytest.mark.usefixtures("looped")
def test_the_dashboard_gets_the_newest_state(full: str, conn: sqlite3.Connection) -> None:
    start = LAST - 30 * HOUR
    d = ready(full, conn, chooses(), start)
    LiquidationRepository(conn).add(
        [event(ETH, "BUY", 100, start - HOUR, 7)], [(ETH, start - DAY, start)]
    )
    d.at(start + minutes(1))
    views = LiveRepository(conn)
    at_, x = views.latest(LIQUIDATIONS)[""]
    assert at_ == d.now and set(x["coins"]) == {BTC, ETH}
    assert x["coins"][ETH]["real"]["last_24h"]["longs_usdt"] == 700
    assert x["coins"][BTC]["real"] is None
    top = x["coins"][ETH]["estimated"]["shorts_above"]
    assert len(top) == 1 and top[0][0] > x["coins"][ETH]["close"]
    assert views.latest(AGREEMENT)[""][1]["verdict"] == "too early to say"
    trial = d.repo.newest()
    assert trial is not None and d.repo.result(trial.trial_id, Side.AI) is not None


def test_ranks() -> None:
    assert liquidations._ranks([5, 1, 5, 2]).tolist() == [3.5, 1, 3.5, 2]


def test_the_boxes_do_not_depend_on_the_data() -> None:
    """Two levels half a percent apart or closer may be one cluster; the grid is fixed."""
    assert math.floor(math.log(101.5) / clusters.WIDTH) != math.floor(
        math.log(103.5) / clusters.WIDTH
    )
