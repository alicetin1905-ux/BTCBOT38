"""Phase 13: open positions are followed on every trade, also after an interruption.

A simulated account (entry 100, stop 98, targets 103, 105 and 107) and invented trades.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from btcbot.contracts.common import Side, Timeframe
from btcbot.contracts.events import EventRestriction
from btcbot.contracts.market import Candle, FundingRate, PublicTrade, Ticker
from btcbot.contracts.paper import MarketStep
from btcbot.contracts.trading import PaperPosition
from btcbot.orchestrator.following import Fetch, Follower
from btcbot.storage.market_repo import MarketRepository
from tests.paper_helpers import BTC, ETH, SOL, D, Desk, T, proposal
from tests.quant_helpers import candle
from tests.strategy_helpers import cfg

SEC, M5 = timedelta(seconds=1), timedelta(minutes=5)
FREE = cfg(
    costs={"taker_fee_pct": 0, "maker_fee_pct": 0, "base_slippage_bps": 0},
    paper={"funding_reserve_pct": 0},
)


class Rig:
    """An account with one coin (or none) and a follower. ``at`` counts seconds from T."""

    def __init__(self, position: bool = True, fetch: Fetch | None = None) -> None:
        self.desk = Desk(FREE)
        self.engine = self.desk.engine
        self.market = MarketRepository(self.desk.conn)
        self.forming: dict[tuple[str, Timeframe], Candle] = {}
        self.tickers: dict[str, Ticker] = {}
        self.slippage: Decimal | None = D(0)
        self.rule: Callable[[], EventRestriction | None] = lambda: EventRestriction.NONE
        self.f = Follower(
            FREE, self.engine, self.market, (BTC, ETH, SOL), forming=self.forming,
            tickers=self.tickers, slippage=lambda s, t: self.slippage,
            entry_rule=lambda s, t: self.rule(), fetch=fetch,
        )  # fmt: skip
        self.n = 0
        if position:
            assert self.desk.submit(proposal()).approved
            step = MarketStep(
                symbol=ETH, start=T, end=T + SEC, open=D(100), high=D(100), low=D(100),
                close=D(100), volume=D(10**9),
            )  # fmt: skip
            self.engine.step(step, None)

    def trade(self, at: float, price: str, size: str = "1000000", s: str = ETH, **o: Any) -> None:
        self.n += 1
        t = PublicTrade(
            symbol=s, taker_side=Side.BUY, price=D(price), size=D(size),
            trade_id=str(self.n), source="bybit.ws",
            source_ts=T + at * SEC, ingest_ts=T + at * SEC, **o,
        )  # fmt: skip
        self.f.on_trades([t])

    def tick(self, at: float) -> None:
        self.f.tick(T + at * SEC)

    def bar(self, k: int, o: float, h: float, lo: float, c: float) -> Candle:
        row = candle(k, o, h, lo, c, start=T).model_copy(update={"symbol": ETH, "volume": D(10**9)})
        self.market.upsert_candles([row])
        return row

    @property
    def held(self) -> PaperPosition | None:
        return self.engine.positions[0] if self.engine.positions else None

    def end(self) -> str:
        """How the position ended: the purposes of its fills after the entry."""
        return " ".join(f"{f.purpose.value}@{f.price:g}" for f in self.desk.repo.fills()[1:])


def quote(at: float, rate: str, next_at: float) -> Ticker:
    return Ticker(
        symbol=ETH, source="bybit.ws", last_price=D(100), funding_rate=D(rate),
        source_ts=T + at * SEC, next_funding_time=T + next_at * SEC, ingest_ts=T + at * SEC,
    )  # fmt: skip


# ----------------------------------------------------------- live trades
def test_the_smallest_touch_of_the_stop_is_seen() -> None:
    r = Rig()
    r.trade(1, "100")
    r.trade(3.2, "97.99", "0.01")  # one trade in between
    r.trade(3.3, "100")
    r.tick(6)
    assert r.held is not None  # the step until second 5 waits two seconds for late trades
    r.tick(7)
    assert r.end() == "STOP@98"


def test_a_late_trade_counts_in_the_next_step() -> None:
    r = Rig()
    r.trade(1, "100")
    r.trade(6, "100")
    r.tick(7)
    r.trade(4, "97.5")
    r.trade(8, "100")
    r.tick(12)
    assert r.end() == "STOP@98"


def test_a_late_trade_is_not_the_opening_price() -> None:
    r = Rig()
    r.trade(1, "100")
    r.tick(7)
    r.trade(4, "97.5")
    r.trade(6, "100")
    r.tick(12)
    assert r.end() == "STOP@98"  # as an opening price it would have been 97.5


def test_a_block_trade_is_not_a_price() -> None:
    r = Rig()
    r.trade(1, "100")
    r.trade(3, "90", is_block_trade=True)
    r.tick(7)
    assert r.held is not None


def test_other_coins_do_not_matter() -> None:
    r = Rig()
    r.trade(1, "100")
    r.trade(1, "10", s=SOL)
    r.tick(7)
    assert r.held is not None
    mark = r.engine.mark(ETH)
    assert mark == (D(100), T + 5 * SEC)


def test_without_new_trades_the_last_price_is_only_valid_for_a_while() -> None:
    limit = float(FREE.data.trade_stale_after_seconds)
    r = Rig()
    r.trade(1, "100")
    r.tick(limit + 60)
    mark = r.engine.mark(ETH)
    assert mark is not None
    assert mark[1] <= T + (limit + 1) * SEC  # and not until now
    r.trade(limit + 70, "90")
    r.tick(limit + 78 + FREE.desk.bar_wait_seconds)
    assert r.end() == "STOP@90"  # the first price after the silence


# ------------------------------------------------------- interruptions
def test_a_complete_bar_counts_as_it_is() -> None:
    """Off from second 4 to minute 12: bar 1 (5 to 10 min) is entirely in it."""
    r = Rig()
    r.bar(0, 100, 101, 99.5, 101)
    r.bar(1, 101, 103.5, 100.5, 102)
    r.forming[(ETH, Timeframe.M5)] = candle(2, 102, 102.5, 101.5, 102, start=T).model_copy(
        update={"symbol": ETH, "source_ts": T + 722 * SEC}
    )
    r.trade(720, "102")
    r.tick(721)
    assert r.end().startswith("TP1@103")
    assert r.held is not None
    assert r.held.data_gaps == 0
    assert r.f.holes == 1


@pytest.mark.parametrize(
    ("first", "high", "low", "end"),
    [(100, 103.5, 99.5, ""), (100, 100.5, 97.9, "STOP@98"), (97, 100.5, 96.9, "STOP@98")],
)
def test_a_partial_bar_only_counts_against_the_position(
    first: float, high: float, low: float, end: str
) -> None:
    """The extreme may be from before the interruption. The doubt is never an advantage."""
    r = Rig()
    r.bar(0, first, high, low, 100)
    r.forming[(ETH, Timeframe.M5)] = candle(1, 100, 100, 100, 100, start=T).model_copy(
        update={"symbol": ETH, "source_ts": T + 322 * SEC}
    )
    r.trade(320, "100")
    r.tick(321)
    assert r.end() == end


def test_a_bar_that_goes_on_ends_with_the_first_trade_after_the_hole() -> None:
    r, seen = Rig(), list[MarketStep]()
    real = r.engine.step
    r.engine.step = lambda m, rule, f=None: (seen.append(m), real(m, rule, f))[1]  # type: ignore
    r.bar(0, 100, 101, 99, 100)
    r.forming[(ETH, Timeframe.M5)] = candle(1, 100, 102, 99, 102, start=T).model_copy(
        update={"symbol": ETH, "source_ts": T + 322 * SEC}
    )
    r.trade(320, "101")
    r.trade(321, "102")
    r.tick(321)
    assert [(m.end, m.close) for m in seen] == [(T + M5, D(100)), (T + 320 * SEC, D(101))]


def test_a_bar_may_come_a_little_later() -> None:
    r = Rig()
    r.trade(310, "100")
    r.tick(311)
    r.bar(0, 100, 100, 97, 100)
    r.tick(331)
    assert r.end() == "STOP@98"


def test_a_hole_is_counted_and_the_first_price_decides() -> None:
    r = Rig()
    r.trade(1000, "101")
    r.tick(1001)
    mark = r.engine.mark(ETH)
    assert mark is not None
    assert mark[1] == T + SEC  # it waits for the bars
    wait = FREE.desk.bar_wait_seconds
    r.trade(1000 + wait, "101")
    r.tick(1000 + wait + 8)
    assert r.held is not None
    assert r.held.data_gaps == 1


def test_the_missing_bars_are_asked_once() -> None:
    asked = []

    async def go() -> Rig:
        async def fetch(s: str, a: Any, b: Any) -> None:
            asked.append((s, a))
            r.bar(0, 100, 100, 97, 100)
            r.bar(1, 100, 100, 99, 100)
            r.bar(2, 100, 100, 99, 100)

        r = Rig(fetch=fetch)
        r.trade(900, "100")
        for at in range(901, 906):
            r.tick(at)
            await asyncio.sleep(0)
        return r

    r = asyncio.run(go())
    assert asked == [(ETH, T)]
    assert r.end() == "STOP@98"


def test_a_question_without_an_answer_is_not_repeated() -> None:
    asked = []

    async def go() -> Rig:
        async def fetch(s: str, a: Any, b: Any) -> None:
            asked.append(s)

        r = Rig(fetch=fetch)
        r.trade(900, "100")
        for at in range(901, 930):
            r.trade(at, "100")
            r.tick(at)
            await asyncio.sleep(0)
        return r

    r = asyncio.run(go())
    assert asked == [ETH]
    assert r.held is not None
    assert r.held.data_gaps == 1


def test_a_lost_connection_keeps_what_was_received() -> None:
    r = Rig()
    r.trade(1, "100")
    r.trade(3, "97")
    r.f.interrupted()
    r.tick(4)
    assert r.end() == "STOP@98"


def test_a_second_interruption_while_the_first_is_not_settled() -> None:
    r = Rig()
    r.trade(1000, "100")
    r.tick(1001)  # it waits for the bars of the first hole
    r.trade(1003, "97.5")
    r.f.interrupted()
    r.tick(1005)
    assert r.end() == "STOP@98"
    r = Rig()
    r.trade(1000, "100")
    r.f.interrupted()  # before the first look
    assert r.held is not None
    r.tick(1001)
    assert r.engine.positions[0].data_gaps == 1


def test_a_waiting_entry_needs_uninterrupted_trades() -> None:
    r = Rig(position=False)
    r.trade(-20, "100")
    r.tick(-10)
    assert r.desk.submit(proposal()).approved
    r.f.interrupted()
    r.tick(1)
    assert r.engine.pending == ()
    assert r.desk.repo.orders()[0].reason == "the trades of this coin were interrupted"


# ----------------------------------------------------------- entry, costs
def test_an_entry_pays_the_slippage_of_that_moment() -> None:
    r = Rig(position=False)
    r.trade(-20, "100")
    r.tick(-10)
    assert r.desk.submit(proposal()).approved
    r.slippage = D(10)
    r.trade(0.5, "100")
    r.trade(3, "100")
    r.tick(7)
    assert r.held is not None
    assert r.held.entry_price == D("100.1")


def test_a_failing_rule_blocks_the_entry_and_nothing_else() -> None:
    def fail() -> EventRestriction:
        raise RuntimeError("synthetic")

    r = Rig(position=False)
    seen: list[Any] = []
    real = r.engine.step
    r.engine.step = lambda m, rule, f=None: (seen.append(rule), real(m, rule, f))[1]  # type: ignore
    r.trade(-20, "100")
    r.tick(-10)
    assert r.desk.submit(proposal()).approved
    r.rule = fail
    r.trade(1, "100")
    r.tick(7)
    assert seen[-1] is None  # unknown: a paper account does not fill then


# --------------------------------------------------------------- funding
def test_the_last_announced_rate_is_paid() -> None:
    r = Rig()
    r.trade(1, "100")
    for at, rate, moment in (
        (2, "0.0001", 3600),
        (3500, "0.001", 3600),
        (3601, "0.5", 3600),
    ):  # late
        r.tickers[ETH] = quote(at, rate, moment)
        for s in range(int(at), int(at) + 90, 5):
            r.trade(s, "100")
            r.tick(s)
        if at == 2:
            for s in range(95, 3500, 5):
                r.trade(s, "100")
                r.tick(s)
    p = r.held
    assert p is not None
    assert p.funding_paid == p.open_quantity * 100 * D("0.001")
    assert p.missing_funding == 0


def test_an_official_rate_goes_before_the_announced_one() -> None:
    r = Rig()
    r.tickers[ETH] = quote(3590, "0.001", 3600)
    r.market.save_funding(
        [FundingRate(symbol=ETH, funding_time=T + 3600 * SEC, funding_rate=D("0.002"),
                     source="bybit.ws", source_ts=T + 3600 * SEC, ingest_ts=T + 3600 * SEC)]
    )  # fmt: skip
    for s in range(2, 3620, 5):
        r.trade(s, "100")
        r.tick(s)
    p = r.held
    assert p is not None
    assert p.funding_paid == p.open_quantity * 100 * D("0.002")


# --------------------------------------------------------------- failure
def test_a_failing_step_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rig()
    r.trade(1, "100")
    r.trade(3, "97")
    r.trade(8, "100")
    real, fails = r.engine.step, [True, True]

    def step(*a: Any) -> None:
        if fails and fails.pop():
            raise OSError("disk full")
        real(*a)

    monkeypatch.setattr(r.engine, "step", step)
    r.tick(12)
    r.tick(13)
    assert r.held is not None
    r.tick(14)
    assert r.end() == "STOP@98"
