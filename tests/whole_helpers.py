"""An invented market for the complete system (synthetic, test-only).

Raw exchange messages go in, and everything after that is the real program: parsing, order
book, scan with the real strategies, committee, supervisor, Risk Engine, paper engine and
memory. Only the answers of the model and the scheduling (one clock that the test turns,
instead of processes) are made here.
"""

from __future__ import annotations

import asyncio
import math
import shutil
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from btcbot.btc_influence.engine import BTC
from btcbot.committee.gather import event_risk
from btcbot.committee.provider import AiProvider, AiRequest
from btcbot.committee.replies import leaves
from btcbot.config.models import AppConfig
from btcbot.contracts.analysis import LiveStress, MicrostructureAssessment
from btcbot.contracts.committee import CallStage, MarketSnapshot
from btcbot.contracts.common import Timeframe
from btcbot.contracts.events import EventRestriction, SourceFetch
from btcbot.contracts.operations import CandidateOutcome, CandidateStage, CoinScan
from btcbot.contracts.research import ValidationStage
from btcbot.contracts.tournament import ValidationRun
from btcbot.contracts.trading import PaperPosition, StrategySignal
from btcbot.core.time import floor, to_epoch_ms
from btcbot.data.live import LiveMarketData, build_topics
from btcbot.data.resample import resample
from btcbot.events.registry import enabled_sources
from btcbot.microstructure.engine import MicrostructureEngine
from btcbot.orchestrator.desk import MarketDesk, Upkeep, open_paper
from btcbot.orchestrator.following import Fetch, Follower, Tee
from btcbot.orchestrator.trading import Seen, Trader, look_again
from btcbot.storage.db import connect
from btcbot.storage.event_repo import EventRepository
from btcbot.storage.live_repo import LiveRepository
from btcbot.storage.market_repo import MarketRepository
from btcbot.storage.memory_repo import MemoryRepository
from btcbot.storage.paper_repo import PaperRepository
from btcbot.storage.strategy_repo import StrategyRepository
from btcbot.strategies.momentum import MomentumContinuation
from btcbot.tournament.governance import Registry
from btcbot.tournament.scan import View, scan_coin
from tests.committee_helpers import Scripted, answer
from tests.paper_helpers import instrument
from tests.quant_helpers import START
from tests.strategy_helpers import Bar, candles, cfg, moves

M5, SEC = timedelta(minutes=5), timedelta(seconds=1)
HIGHER = (Timeframe.M15, Timeframe.M30, Timeframe.H1, Timeframe.H4)
ETH = "ETHUSDT"
COINS = (BTC, ETH)


def settings(coins: Sequence[str]) -> AppConfig:
    # The rules are the real ones. Only the invented history is shorter than 30 days.
    return cfg(universe={"symbols": coins}, watchdog={"history_days": 20})


D = Decimal


#: Enough for the 4H regime, and not more: every scan calculates all of it.
DAYS = 21
#: The candles of the helper are in tens; a real order must fit in the volume.
LOTS = 100


def rising() -> list[Bar]:
    """Weeks of rising daily waves, eight quiet hours near a top, and a strong 15M close out
    of them. Ends with the bar that confirms the breakout."""
    out: list[Bar] = []

    def base(k: int) -> float:
        day, f = divmod(k / 288, 1)
        up = 20 * f / 0.6 if f < 0.6 else 20 - 12 * (f - 0.6) / 0.4
        return 900 + 8 * day + up + 2 * math.sin(2 * math.pi * k / 36)

    for k in range(DAYS * 288 + 168):
        o, c = base(k), base(k + 1)
        out.append((o, max(o, c) + 0.3, min(o, c) - 0.3, c, 30 if c > o and k % 36 < 9 else 10))
    p = round(out[-1][3], 1)
    out[-1] = (*out[-1][:3], p, out[-1][4])
    out += [b for _ in range(8) for b in moves([(0, p), (3, p + 2), (9, p - 2), (12, p)])]
    return [
        *out,
        (p, p + 1.8, p - 0.3, p + 1.6, 28),
        (p + 1.6, p + 3.4, p + 1.5, p + 3.2, 28),
        (p + 3.2, p + 4.8, p + 3, p + 4.6, 28),
    ]


BARS = rising()
#: The order flow of five minutes must be complete at the close.
WARM = timedelta(seconds=310)
#: The moment at which the last bar closes, and the price then.
CLOSE = START + len(BARS) * M5
PRICE = D(str(round(BARS[-1][3], 1)))


def approve(conn: Any, at: datetime) -> None:
    """Through the real governance, with invented evidence."""
    s, r = MomentumContinuation(settings(COINS)), Registry(StrategyRepository(conn), lambda: at)
    r.register(s)
    for stage in ValidationStage:
        r.record_validation(
            ValidationRun(
                run_id=f"synthetic {stage.value}",
                stage=stage,
                strategy_id=s.id,
                strategy_version=s.version,
                parameter_hash=s.parameter_hash(),
                passed=True,
                finished_at=at,
                summary="synthetic",
            )
        )
    r.approve(s.id, s.version, "a test")


@lru_cache(maxsize=1)
def _template(folder: Path) -> Path:
    """The history without its last two bars, in a database that every test copies."""
    path = folder / "template.sqlite"
    conn = connect(path)
    market, until = MarketRepository(conn), CLOSE - 2 * M5
    for coin, scale in ((BTC, 1.0), (ETH, 0.5)):
        rows = [
            c.model_copy(update={"symbol": coin})
            for c in candles(
                [
                    (b[0] * scale, b[1] * scale, b[2] * scale, b[3] * scale, b[4] * LOTS)
                    for b in BARS[:-2]
                ]
            )
        ]
        market.upsert_candles(rows)
        for tf in HIGHER:
            market.upsert_candles(resample(rows, tf, until, until))
        market.save_instruments([instrument(coin, retrieved_at=CLOSE - timedelta(hours=1))])
    approve(conn, CLOSE - timedelta(days=1))
    conn.close()
    return path


def meeting(request: AiRequest, **over: Any) -> dict[str, Any]:
    """What an agreeable committee and supervisor answer. The facts they quote are true."""
    known = leaves(request.shared[request.shared.index("{") :])
    good = [k for k, v in known.items() if k.startswith("timeframes.") and v is not None][:3]
    quotes = [{"ref": k, "value": str(known[k]), "claim": "as shown"} for k in good]
    if request.stage is CallStage.REVIEW:
        body: dict[str, Any] = {
            "evidence": quotes,
            "strongest_objection": "the move is already under way",
            "verdict": "APPROVE",
            "reason": "no decisive objection",
        }
        return {**body, **over}
    if request.stage is CallStage.CHALLENGE:
        body = answer(request)
        body["challenges"][0]["evidence"] = quotes[:1]
        return body
    chosen = {"strategy_id": "momentum"} if request.stage is CallStage.FINAL else {}
    return {**answer(request, evidence=quotes, **chosen), **over}


_SCANS: dict[Any, tuple[CoinScan, View | None, MarketSnapshot | None]] = {}


class World:
    """The whole market process with invented streams. ``price`` is what the test says."""

    def __init__(
        self,
        folder: Path,
        script: Callable[[AiRequest], Any] = meeting,
        *,
        path: Path | None = None,
        start: datetime = CLOSE - WARM,
        fetch: Fetch | None = None,
        coins: Sequence[str] = (BTC,),
    ) -> None:
        self.cfg, self.coins, self.tampered = settings(coins), tuple(coins), False
        if path is None:
            path = folder / "world.sqlite"
            shutil.copy(_template(folder.parent), path)
        self.path, self.now = path, start
        self.conn = connect(path)
        self.provider: AiProvider = Scripted(script)
        self.price = {BTC: D(str(round(BARS[-2][3], 1)))}
        self.price[ETH] = self.price[BTC] / 2
        self.lean = {s: 4 for s in self.coins}  # taker buys for every sell
        self.size = dict.fromkeys(self.coins, D(28) * LOTS / 300 / 5)  # as in the bars
        self.silent: set[str] = set()  # topics that send nothing
        self.connected = True
        self.u, self.n = dict.fromkeys(self.coins, 10), 0
        self.books: dict[str, dict[str, dict[str, str]]] = {}
        self.depth = ("200", "100")  # on every level, bids and asks
        self.bar: dict[tuple[str, Timeframe], list[D]] = {}
        self.opened: set[str] = set()
        self.market, self.views = MarketRepository(self.conn), LiveRepository(self.conn)
        self.memory = MemoryRepository(self.conn)
        paper = open_paper(self.cfg, self.conn, self.now)
        assert paper is not None
        self.paper = paper
        frames = (Timeframe.M5, *HIGHER)
        topics = build_topics(self.coins, frames, 200, liquidations=True)
        self.engine = MicrostructureEngine(self.cfg.microstructure, self.cfg.data, self.coins)
        self.live = LiveMarketData(self.cfg.data, self.market, topics, clock=self.clock)
        self.live.ws.stats.connects = 1
        self.upkeep = Upkeep(self.cfg, self.conn, self.coins, self.clock)
        self.trader = Trader(
            self.cfg,
            self.conn,
            paper,
            look=self.look,
            book=self.book,
            stress=lambda t: self.engine.stress(BTC, t),
            open_provider=lambda: self.provider,
            clock=self.clock,
            sleep=self.sleep,
        )
        self.follower = Follower(
            self.cfg,
            paper,
            self.market,
            self.coins,
            forming=self.live.forming,
            tickers=self.live.latest_ticker,
            slippage=lambda s, t: self._slippage(s, t),
            entry_rule=self.entry_rule,
            fetch=fetch,
        )
        self.live.observe(Tee(self.engine, self.follower))
        self.desk = MarketDesk(
            self.cfg, self.conn, self.coins, self.live, self.engine, self.scan, self.clock,
            self.trader.offer,
        )  # fmt: skip
        self.also: Callable[[], Awaitable[None]] | None = None  # during the meeting

    def clock(self) -> datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        return None

    # -------------------------------------------------- what processes do
    async def scan(
        self, s: str, t: datetime, m: MicrostructureAssessment | None, b: LiveStress | None
    ) -> tuple[CoinScan, View | None, MarketSnapshot | None]:
        key = (s, t, m.model_dump_json() if m else "", str(b), self.coins)
        if self.tampered:
            return scan_coin(str(self.path), self.cfg, s, t, m, b)
        if key not in _SCANS:  # the same question about the same database
            _SCANS[key] = scan_coin(str(self.path), self.cfg, s, t, m, b)
        return _SCANS[key]

    async def look(
        self,
        s: MarketSnapshot,
        c: StrategySignal,
        t: datetime,
        b: LiveStress | None,
        others: tuple[str, ...],
    ) -> Seen:
        if self.also is not None:
            await self.also()
        return look_again(str(self.path), self.cfg, s, c, t, b, others)

    def book(self, s: str, t: datetime) -> MicrostructureAssessment:
        return self.engine.assess(s, t, D(2000))

    def _slippage(self, s: str, t: datetime) -> Decimal | None:
        found = self.book(s, t).est_slippage_bps
        return None if found is None else D(str(found))

    def entry_rule(self, s: str, t: datetime) -> EventRestriction | None:
        h = self.upkeep.last_health
        if not self.live.entries_allowed(t)[0] or h is None or not h.entries_allowed:
            return None
        return event_risk(self.conn, self.cfg, s, t).restriction

    # ---------------------------------------------------- the exchange
    def _send(self, topic: str, body: dict[str, Any]) -> None:
        if self.connected and topic not in self.silent:
            ms = to_epoch_ms(self.now) - 20
            self.live.handle({"topic": topic, "ts": ms, **body}, self.now)

    def _second(self, s: str) -> None:
        """Everything one coin sends in a second: ticker, book, trades, forming bars."""
        p, ms = self.price[s], to_epoch_ms(self.now) - 20
        tick = {
            "symbol": s, "lastPrice": str(p), "fundingRate": "0.0001",
            "nextFundingTime": str(to_epoch_ms(floor(self.now, 8 * M5 * 12) + 8 * M5 * 12)),
            "openInterest": "1000", "turnover24h": "1000000", "volume24h": "1000",
        }  # fmt: skip
        first = s not in self.opened
        self._send(f"tickers.{s}", {"type": "snapshot", "data": tick, "cs": 1})
        now = {
            "b": {str(p - D("0.01") * k): self.depth[0] for k in range(1, 41)},
            "a": {str(p + D("0.01") * k): self.depth[1] for k in range(1, 41)},
        }
        old = self.books.get(s)
        self.books[s] = now
        self.u[s] += 1
        changed = {
            side: [[k, "0"] for k in (old or {side: {}})[side] if k not in rows]
            + [*map(list, rows.items())]
            for side, rows in now.items()
        }
        kind = "delta" if old else "snapshot"
        self._send(
            f"orderbook.200.{s}",
            {
                "type": kind,
                "data": {"s": s, "u": self.u[s], "seq": self.u[s], **changed},
                "cts": ms,
            },
        )
        volume = self._send_trades(s)
        for tf in (Timeframe.M5, *HIGHER):
            self._kline(s, tf, p, volume, first)
        self.opened.add(s)

    def _send_trades(self, s: str) -> Decimal:
        p, rows = self.price[s], []
        for side in ("Buy",) * self.lean[s] + ("Sell",):
            self.n += 1
            row = {"T": to_epoch_ms(self.now) - 20, "s": s, "S": side, "p": str(p)}
            rows.append({**row, "v": str(self.size[s]), "i": f"t{self.n}"})
        self._send(f"publicTrade.{s}", {"type": "snapshot", "data": rows})
        return self.size[s] * len(rows)

    def _kline(self, s: str, tf: Timeframe, p: Decimal, volume: Decimal, first: bool) -> None:
        start = floor(self.now - timedelta(milliseconds=20), tf.duration)
        b = self.bar.get((s, tf))
        if b is None or b[5] != to_epoch_ms(start):
            if b is not None:
                self._bar(s, tf, b, True)
            b = self._forming(s, tf, start, p) if b is None else [p, p, p, p, D(0), D(0)]
            b[5] = D(to_epoch_ms(start))
            self.bar[(s, tf)] = b
        b[1], b[2], b[3], b[4] = max(b[1], p), min(b[2], p), p, b[4] + volume
        self._bar(s, tf, b, False)

    def _forming(self, s: str, tf: Timeframe, start: datetime, p: Decimal) -> list[Decimal]:
        """A bar that was already forming when we connected, as the exchange would send it."""
        rows = [
            (c.open, c.high, c.low, c.volume)
            for c in self.market.get_candles(s, Timeframe.M5, start, self.now)
        ]
        if start + tf.duration > CLOSE - 2 * M5 >= start:  # the bar before the last one
            k = D(1) if s == BTC else D("0.5")
            o, h, lo, _, v = (D(str(round(x, 4))) for x in BARS[-2])
            rows.append((o * k, h * k, lo * k, v * LOTS))
        if not rows:
            return [p, p, p, p, D(0), D(0)]
        high, low = max(x[1] for x in rows), min(x[2] for x in rows)
        return [rows[0][0], max(high, p), min(low, p), p, sum((x[3] for x in rows), D(0)), D(0)]

    def _bar(self, s: str, tf: Timeframe, b: list[Decimal], done: bool) -> None:
        o, h, lo, c, v, start = b
        end = int(start) + int(tf.duration.total_seconds()) * 1000 - 1
        row = {
            "start": int(start), "end": end, "interval": tf.value, "confirm": done,
            "open": str(o), "high": str(h), "low": str(lo), "close": str(c),
            "volume": str(v), "turnover": str(v * c), "timestamp": to_epoch_ms(self.now) - 20,
        }  # fmt: skip
        self._send(f"kline.{tf.value}.{s}", {"type": "snapshot", "data": [row]})

    def news(self) -> None:
        """Every source answers, and there is nothing special."""
        repo, t = EventRepository(self.conn), self.now
        for s in enabled_sources(self.cfg.events):
            known = timedelta(days=300) if s.spec.is_calendar else None
            repo.log_fetch(
                SourceFetch(
                    source_id=s.spec.source_id, at=t, ok=True, items=1,
                    coverage_from=t - known if known else None,
                    coverage_until=t + known if known else None,
                )
            )  # fmt: skip

    # ------------------------------------------------------------- time
    async def second(self) -> None:
        self.now += SEC
        for s in self.coins:
            self._second(s)
        if self.now.second % 10 == 0:
            self.news()
            await self.upkeep.health()
        self.desk.tick()
        self.follower.tick(self.now)
        if self.now.second % 5 == 0:
            self.trader.beat(self.follower.holes)
        for _ in range(4):
            await asyncio.sleep(0)

    async def run(self, seconds: int, to: str | Decimal | None = None) -> None:
        """Let time pass; the price of BTC goes to ``to`` in a straight line."""
        begin = self.price[BTC]
        for k in range(1, seconds + 1):
            if to is not None:
                p = begin + (D(to) - begin) * k / seconds
                self.price[BTC] = p.quantize(D("0.01"))
                self.price[ETH] = (p / 2).quantize(D("0.01"))
            await self.second()

    async def to_the_close(self) -> None:
        """Five minutes of buying, up to the moment at which the breakout is confirmed."""
        await self.run(int(WARM.total_seconds()), PRICE)

    async def until_judged(self) -> CandidateOutcome:
        """From before the breakout is confirmed to the end of the decision about it."""
        await self.to_the_close()
        for _ in range(45):
            await self.second()
            if found := self.views.candidates():
                return found[0]
        raise AssertionError(f"no candidate: {self.views.newest_scans().get(BTC)}")

    async def until_open(self) -> PaperPosition:
        out = await self.until_judged()
        assert out.stage is CandidateStage.PLACED, out
        await self.run(12)
        return self.paper.positions[0]

    def cut(self) -> None:
        """The connection is lost."""
        self.connected = False
        self.books.clear()
        self.live.ws.stats.disconnects += 1
        self.live.reset_connection_state()

    def back(self) -> None:
        self.connected = True
        self.live.ws.stats.connects += 1

    def copy(self, to: Path) -> Path:
        """The database as it is now: what a new process finds after a stop."""
        self.conn.execute("VACUUM INTO ?", (str(to),))
        return to

    @property
    def account(self) -> PaperRepository:
        return PaperRepository(self.conn)


def go(work: Any) -> Any:
    return asyncio.run(work)
