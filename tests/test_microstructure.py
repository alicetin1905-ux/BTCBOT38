"""Phase 5: local book, recovery, metrics, trade flow, liquidity, execution
quality, assessment, confirmation and recording. Numbers marked "by hand" were
worked out from the formulas in IMPLEMENTATION_PLAN.md, not from the code."""

from __future__ import annotations

import ast
import gzip
import json
import math
import random
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from btcbot.config.loader import load_config
from btcbot.contracts.analysis import (
    ConfirmationVerdict,
    EntryConfirmation,
    ExecutionQuality,
    LiveStress,
    MicrostructureAssessment,
    MicrostructureState,
    SetupKind,
    WallStatus,
)
from btcbot.contracts.common import Direction, Side
from btcbot.contracts.market import OrderBookUpdate
from btcbot.data import bybit_parse as bp
from btcbot.data.live import LiveMarketData, build_topics
from btcbot.microstructure import metrics as m
from btcbot.microstructure.__main__ import largest_notional, main
from btcbot.microstructure.book import BookStatus, LocalBook
from btcbot.microstructure.confirmation import (
    CandleEvidence,
    candle_evidence,
    confirm,
    pullback_depth_score,
)
from btcbot.microstructure.engine import MicrostructureEngine
from btcbot.microstructure.execution import evaluate
from btcbot.microstructure.flow import TradeFlow
from btcbot.microstructure.liquidity import LiquidityTracker, WallEventKind
from btcbot.microstructure.recording import Recorder, RecordingError, Replay, read, replay_at
from btcbot.quant.analysis import analyse
from btcbot.quant.series import Bars
from btcbot.storage.db import connect
from btcbot.storage.market_repo import MarketRepository
from tests.micro_helpers import (
    SIZE,
    SYM,
    Feed,
    at,
    data_cfg,
    delta,
    engine,
    ladder,
    liquidation,
    micro_cfg,
    snap,
    trade,
    view,
)
from tests.quant_helpers import START, candle, quant_cfg

RECORDED = Path(__file__).parent / "fixtures" / "microstructure_eth_recorded.jsonl.gz"
State = MicrostructureState
D = Decimal
# mid 100, spread 0.2 = 20 bps
BIDS = [("99.9", 10), ("99.8", 20)]
ASKS = [("100.1", 10), ("100.2", 30)]


# ==================================================== order-book synchronisation
def test_snapshot_then_deltas_insert_replace_delete() -> None:
    b = LocalBook(SYM)
    assert b.status is BookStatus.EMPTY and b.view() is None
    assert not b.apply(delta(bids=[("99.9", 1)]))  # a delta without a snapshot
    assert b.apply(snap(BIDS, ASKS))
    assert b.apply(delta(bids=[("99.95", 5), ("99.8", 0)], asks=[("100.1", 7)], u=11))
    v = b.view()
    assert v is not None
    assert v.bids == ((D("99.95"), D(5)), (D("99.9"), D(10)))
    assert v.asks == ((D("100.1"), D(7)), (D("100.2"), D(30)))
    assert v.update_id == 11


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        (delta(u=12), "missed"),  # gap
        (delta(u=10, seq=101), "missed"),  # repeat
        (delta(u=11, seq=100), "sequence"),
        (delta(bids=[("98", 0)]), "unknown bid"),
        (delta(asks=[("101", 0)]), "unknown ask"),
        (delta(bids=[("100.1", 1)]), "crossed"),
        (delta(bids=[("99.9", 0), ("99.8", 0)]), "empty"),
    ],
)
def test_every_violation_invalidates_the_book(bad: OrderBookUpdate, why: str) -> None:
    b = LocalBook(SYM)
    b.apply(snap(BIDS, ASKS))
    assert not b.apply(bad)
    assert b.status is BookStatus.DESYNCED and why in b.reason and b.view() is None
    # Later deltas cannot repair it, only a new snapshot can.
    assert not b.apply(delta(u=bad.update_id + 1, seq=9999))
    assert b.apply(snap(BIDS, ASKS, u=500)) and b.synced


def test_level_count_cannot_exceed_the_subscribed_depth() -> None:
    b = LocalBook(SYM)
    b.apply(snap(BIDS, ASKS).model_copy(update={"depth": 2}))
    assert not b.apply(delta(bids=[("99.7", 1)]))
    assert "depth-2" in b.reason


def test_service_reset_replaces_the_book() -> None:
    b = LocalBook(SYM)
    b.apply(snap(BIDS, ASKS, u=900))
    assert b.apply(snap([("50", 1)], [("51", 1)], u=1))
    assert b.apply(delta(bids=[("50.5", 1)], u=2))
    v = b.view()
    assert v is not None and len(v.bids) == 2 and v.bids[1][0] == 50


def test_empty_snapshot_side_and_wrong_symbol() -> None:
    b = LocalBook(SYM)
    assert not b.apply(snap([], ASKS)) and "empty side" in b.reason
    with pytest.raises(ValueError, match="ETHUSDT"):
        b.apply(snap(BIDS, ASKS, symbol="ETHUSDT"))


def test_recorded_real_book_equals_the_independent_best_price_stream() -> None:
    """Real messages. The reference is another topic (orderbook.1) at the same seq."""
    with gzip.open(RECORDED, "rt") as f:
        reference = json.loads(f.readline())["best_by_seq"]
    b, compared = LocalBook("ETHUSDT"), 0
    for rx, msg in read(RECORDED)[1]:
        assert msg is not None
        if not msg["topic"].startswith("orderbook"):
            continue
        assert b.apply(bp.parse_orderbook(msg, rx)), b.reason
        v = b.view()
        assert v is not None and len(v.bids) == len(v.asks) == 50
        ref = reference.get(str(v.sequence))
        if ref:
            compared += 1
            assert (*v.bids[0], *v.asks[0]) == tuple(D(x) for x in ref)
    assert compared == len(reference) > 20


def test_recorded_real_book_detects_any_single_lost_message() -> None:
    msgs = [x for _, x in read(RECORDED)[1] if x and x["topic"].startswith("orderbook")][:60]
    for lost in range(1, len(msgs) - 1):
        b = LocalBook("ETHUSDT")
        results = [b.apply(bp.parse_orderbook(x, at(0))) for x in msgs[:lost] + msgs[lost + 1 :]]
        assert all(results[:lost]) and not any(results[lost:])


# ============================================================ snapshot recovery
def _raw(kind: str, u: int, ts: int, b: list[Any], a: list[Any]) -> dict[str, Any]:
    data = {"s": SYM, "b": b, "a": a, "u": u, "seq": u}
    return {"topic": f"orderbook.200.{SYM}", "type": kind, "ts": ts, "data": data}


def _live(e: MicrostructureEngine, now: list[datetime]) -> tuple[LiveMarketData, list[int]]:
    topics = build_topics([SYM], [], 200, liquidations=True)
    repo = MarketRepository(connect(":memory:"))
    svc = LiveMarketData(data_cfg(), repo, topics, clock=lambda: now[0], observer=e)
    resyncs: list[int] = []
    svc.ws.force_reconnect = lambda: resyncs.append(1)  # type: ignore[method-assign]
    return svc, resyncs


def test_gap_triggers_resubscription_and_a_new_snapshot_recovers() -> None:
    now = [at(0)]
    e = engine()
    svc, resyncs = _live(e, now)
    ms = int(now[0].timestamp() * 1000)
    svc.handle(_raw("snapshot", 5, ms, [["99.9", "1"]], [["100.1", "1"]]), now[0])
    svc.handle(_raw("delta", 6, ms + 1, [["99.8", "1"]], []), now[0])
    assert e.book(SYM, now[0])[0] is not None and resyncs == []
    svc.handle(_raw("delta", 8, ms + 2, [["99.7", "1"]], []), now[0])  # 7 was lost
    svc.handle(_raw("delta", 9, ms + 3, [["99.6", "1"]], []), now[0])
    assert resyncs == [1] and svc.stats.resyncs_requested == 1  # once per connection
    a = e.assess(SYM, now[0], SIZE)
    assert a.state is State.DATA_UNAVAILABLE and not a.book_synchronised
    assert "missed" in a.reasons[0] and a.spread_bps is None and a.execution == ()
    svc.reset_connection_state()
    assert "new snapshot" in e.assess(SYM, now[0], SIZE).reasons[0]
    svc.handle(_raw("snapshot", 1, ms + 4, [["99.9", "1"]], [["100.1", "1"]]), now[0])
    assert e.assess(SYM, now[0], SIZE).book_synchronised


@pytest.mark.parametrize("how", ["malformed", "out_of_order"])
def test_a_dropped_book_message_is_never_silent(how: str) -> None:
    now = [at(0)]
    e = engine()
    svc, resyncs = _live(e, now)
    ms = int(now[0].timestamp() * 1000)
    svc.handle(_raw("snapshot", 5, ms, [["99.9", "1"]], [["100.1", "1"]]), now[0])
    row = ["-1", "1"] if how == "malformed" else ["99.8", "1"]
    svc.handle(_raw("delta", 6, ms - (1000 if how == "out_of_order" else 0), [row], []), now[0])
    assert e.book(SYM, now[0])[0] is None and resyncs == [1]
    assert svc.stats.book_desyncs == 1


def test_a_dropped_trade_message_restarts_the_flow_window() -> None:
    now = [at(0)]
    e = engine()
    svc, resyncs = _live(e, now)
    row = {"T": 1797884197902, "s": SYM, "S": "Buy", "v": "1", "p": "100", "i": "a", "BT": False}
    msg = {"topic": f"publicTrade.{SYM}", "type": "snapshot", "ts": 1797884197902}
    svc.handle({**msg, "data": [row]}, now[0])
    assert e.symbols[SYM].flow.session_cvd == 100
    svc.handle({**msg, "data": [{**row, "S": "?"}]}, now[0])
    assert e.symbols[SYM].flow.covered_since is None and resyncs == []


def test_disconnect_discards_everything() -> None:
    e = engine()
    f = Feed(e)
    f.start()
    f.calm(1, 70)
    assert e.assess(SYM, at(70), SIZE).state is State.BALANCED
    e.on_disconnect()
    assert e.assess(SYM, at(70), SIZE).state is State.DATA_UNAVAILABLE
    f.start(71)
    f.calm(72, 100)
    a = e.assess(SYM, at(100), SIZE)  # synchronised again, history still building
    assert a.book_synchronised and a.state is State.DATA_UNAVAILABLE
    assert len(a.unavailable_inputs) == 2 and a.quality_score is None
    f.calm(100, 135)
    assert e.assess(SYM, at(135), SIZE).state is State.BALANCED


def test_observer_needs_one_book_per_symbol() -> None:
    repo = MarketRepository(connect(":memory:"))
    topics = [f"orderbook.50.{SYM}", f"orderbook.200.{SYM}"]
    with pytest.raises(ValueError, match="one order-book depth"):
        LiveMarketData(data_cfg(), repo, topics, observer=engine())


# =================================================== spread, depth and imbalance
def test_spread_depth_imbalance_by_hand() -> None:
    v = view(BIDS, ASKS)
    assert v.mid == 100
    assert m.spread_bps(v) == pytest.approx(20)  # 0.2 / 100
    assert m.depth_usdt(v.bids, 1) == 999 and m.depth_usdt(v.bids, 5) == 2995
    assert m.depth_usdt(v.asks, 2) == 4007
    assert m.imbalance(v, 1) == pytest.approx(-2 / 2000)
    assert m.imbalance(v, 5) == pytest.approx((2995 - 4007) / 7002)
    assert m.concentration(v.asks, 20) == pytest.approx(3006 / 4007)
    assert m.median_level(v.asks) == D("2003.5")


def test_imbalance_bounds_and_symmetry() -> None:
    rng = random.Random(5)
    for _ in range(100):
        b = [(100 - i, rng.randint(1, 10**6)) for i in range(1, 21)]
        a = [(100 + i, rng.randint(1, 10**6)) for i in range(1, 21)]
        for n in m.DEPTH_LEVELS:
            x = m.imbalance(view(b, a), n)
            assert -1 < x < 1
            assert (x > 0) == (m.depth_usdt(view(b, a).bids, n) > m.depth_usdt(view(b, a).asks, n))


def test_band_depth_uses_at_least_five_levels() -> None:
    v = view(*ladder(n=30))  # levels 1 bps apart, about 100,000 USDT each
    near = m.band_depth(v.asks, v.mid, D(8))
    assert near == float(sum(p * q for p, q in v.asks[:8]))
    coarse = view([(90 - i, 1) for i in range(9)], [(110 + i, 1) for i in range(9)])
    assert m.band_depth(coarse.asks, coarse.mid, D(5)) == 110 + 111 + 112 + 113 + 114


# ======================================================== slippage and execution
def test_walk_by_hand() -> None:
    v = view(BIDS, ASKS)
    one = m.walk(v, Side.BUY, D(1001))  # exactly the first level
    assert (one.average, one.worst, one.levels) == (D("100.1"), D("100.1"), 1)
    two = m.walk(v, Side.BUY, D(3005))  # 10 at 100.1 + 20 at 100.2 = 30 for 3005
    assert two.quantity == 30 and two.average == D(3005) / 30 and two.worst == D("100.2")
    sell = m.walk(v, Side.SELL, D(1997))  # 10 at 99.9 + 10 at 99.8 = 20 for 1997
    assert sell.quantity == 20 and sell.average == D("99.85")
    short = m.walk(v, Side.BUY, D(5000))
    assert not short.complete and short.filled == 4007 and short.average is None
    with pytest.raises(ValueError, match="positive"):
        m.walk(v, Side.BUY, D(0))


def test_execution_quality_by_hand() -> None:
    loose = micro_cfg(
        max_spread_bps=50, max_slippage_bps=7, max_total_cost_bps=17, max_depth_share=1
    )
    q = evaluate(view(BIDS, ASKS), Side.BUY, D(3005), at(0), loose)
    assert q.adequate and q.levels_used == 2
    assert q.spread_cost_bps == pytest.approx(10)
    assert q.slippage_bps == pytest.approx(6.66667, abs=1e-4)  # 100.16667 vs 100.1
    assert q.impact_bps == pytest.approx(10)
    assert q.total_cost_bps == pytest.approx(16.66667, abs=1e-4)
    assert q.depth_share == pytest.approx(3005 / 4007)


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"max_spread_bps": 19}, "spread 20.00"),
        ({"max_slippage_bps": 6}, "slippage 6.67"),
        ({"max_total_cost_bps": 16}, "spread + slippage 16.67"),
        ({"max_depth_share": "0.5"}, "of the depth within"),
    ],
)
def test_each_execution_limit_rejects(over: dict[str, Any], why: str) -> None:
    base = {"max_spread_bps": 50, "max_slippage_bps": 50, "max_total_cost_bps": 50}
    cfg = micro_cfg(**{**base, "max_depth_share": 1, **over})
    q = evaluate(view(BIDS, ASKS), Side.BUY, D(3005), at(0), cfg)
    assert not q.adequate and len(q.reasons) == 1 and why in q.reasons[0]


def test_size_beyond_the_visible_book_is_inadequate_not_estimated() -> None:
    q = evaluate(view(BIDS, ASKS), Side.SELL, D(5000), at(0), micro_cfg())
    assert not q.adequate and not q.complete
    assert q.slippage_bps is None and q.total_cost_bps is None and q.average_price is None


def test_cost_never_falls_with_size() -> None:
    rng = random.Random(9)
    v = view(
        [(1000 - i, rng.randint(1, 50)) for i in range(1, 41)],
        [(1000 + i, rng.randint(1, 50)) for i in range(1, 41)],
    )
    for side in Side:
        costs = [
            evaluate(v, side, D(n), at(0), micro_cfg()).total_cost_bps
            for n in range(500, 400_000, 7001)
        ]
        assert all(c is not None for c in costs)
        assert costs == sorted(costs)  # type: ignore[type-var]


# ================================================================ trade flow, CVD
def flow(**over: object) -> TradeFlow:
    return TradeFlow(
        micro_cfg(
            flow_short_seconds=10, flow_long_seconds=30, liquidation_window_seconds=30, **over
        )
    )


def test_cvd_and_ratios_by_hand() -> None:
    f = flow()
    f.add([trade("BUY", 100, 3, 0.5), trade("SELL", 100, 1, 5)])  # +300 -100
    f.add([trade("BUY", 110, 1, 25), trade("SELL", 100, 2, 29)])  # +110 -200
    s = f.state(at(30.5))  # the trade at 0.5 is exactly 30 s old: outside (lo, now]
    assert s.long is not None and s.short is not None and s.prior is not None
    assert s.long.cvd == -190 and s.long.buy == 110 and s.long.sell == 300
    assert s.buy_sell_ratio == pytest.approx(110 / 300)
    assert s.short.cvd == -90 and s.prior.cvd == -100
    assert s.acceleration == pytest.approx((310 / 10) / (100 / 20))
    assert f.session_cvd == 110  # +300 -100 +110 -200
    assert s.trades == 3


def test_cvd_counts_duplicates_once_and_leaves_out_block_trades() -> None:
    f = flow()
    f.add([trade("BUY", 100, 1, 1, "x")])
    f.add([trade("BUY", 100, 1, 2, "x"), trade("SELL", 100, 50, 2, "y", block=True)])
    assert f.session_cvd == 100 and f.duplicates == 1 and f.block_trades == 1


def test_windows_are_undefined_until_covered() -> None:
    f = flow()
    assert f.state(at(0)).short is None
    f.add([trade("BUY", 100, 1, 0)])
    assert f.state(at(9.9)).short is None
    s = f.state(at(10))
    assert s.short is not None and s.long is None and s.acceleration is None
    assert f.state(at(30)).long is not None
    f.reset()
    assert f.state(at(31)).short is None and f.session_cvd == 0


def test_silence_is_zero_flow_not_an_error() -> None:
    f = flow()
    f.add([trade("BUY", 100, 1, 0)])
    s = f.state(at(100))
    assert s.trades == 0 and s.long is not None and s.long.delta == 0
    assert s.acceleration is None and s.buy_sell_ratio is None


def test_trade_size_distribution() -> None:
    f = flow()
    f.add([trade("BUY", 100, 1, t, f"s{t}") for t in range(1, 20)] + [trade("BUY", 100, 21, 20)])
    s = f.state(at(31))  # covered since 1 s; the trade at 1 s has just left the window
    assert s.trades == 19
    assert [s.median_trade, s.p90_trade, s.max_trade] == [D(100), D(100), D(2100)]
    assert s.large_share == pytest.approx(2100 / 3900)


def test_exhaustion_absorption_and_fading() -> None:
    stuck = flow()  # buyers dominate, price does not move
    stuck.add([trade("BUY", 100, 5, t, f"{t}") for t in range(31)])
    ex = stuck.state(at(30.5)).exhaustion
    assert ex is not None and (ex.direction, ex.kind) == (1, "absorption")
    fade = flow()  # sellers push price down 1%, then stop
    fade.add([trade("SELL", 100 - t / 20, 5, t, f"{t}") for t in range(21)])
    fade.add([trade("SELL", 99, "0.1", 25)])
    ex = fade.state(at(30.5)).exhaustion
    assert ex is not None and (ex.direction, ex.kind) == (-1, "fading")
    healthy = flow()
    healthy.add([trade("BUY", 100 + t / 20, 5, t, f"{t}") for t in range(31)])
    assert healthy.state(at(30.5)).exhaustion is None


def test_recorded_real_cvd_equals_an_independent_sum() -> None:
    expected, f = D(0), TradeFlow(micro_cfg())
    for rx, msg in read(RECORDED)[1]:
        if msg and msg["topic"].startswith("publicTrade"):
            f.add(bp.parse_public_trades(msg, rx))
            for x in msg["data"]:
                expected += D(x["p"]) * D(x["v"]) * (1 if x["S"] == "Buy" else -1)
    assert f.session_cvd == expected != 0


# ========================================================== liquidity and walls
WALLS: dict[str, object] = {
    "wall_multiple": 5, "wall_min_share": "0.05", "wall_persist_seconds": 10,
    "wall_rapid_cancel_seconds": 3, "wall_link_seconds": 2, "suspicious_cancels": 3,
}  # fmt: skip


def tracker(**over: object) -> LiquidityTracker:
    return LiquidityTracker(micro_cfg(**{**WALLS, **over}))


def wall_book(price: int | None, size: int = 200, t: float = 0) -> Any:
    b, a = ladder()
    return view([(p, size if p == price else q) for p, q in b], a, t)


def run(lt: LiquidityTracker, steps: list[tuple[float, int | None, dict[Any, Any]]]) -> list[Any]:
    for t, price, traded in steps:
        lt.sample(at(t), wall_book(price), traded)
    return [(e.kind, e.price) for e in lt.events]


K = WallEventKind


def test_wall_detection_and_persistence() -> None:
    lt = tracker()
    run(lt, [(0, 9995, {}), (5, 9995, {})])
    (w,) = lt.walls(at(5), wall_book(9995))
    assert w.side is Side.BUY and w.price == 9995 and w.status is WallStatus.NEW
    assert w.distance_bps == pytest.approx(5) and w.multiple_of_median > 19
    (w,) = lt.walls(at(12), wall_book(9995))
    assert w.status is WallStatus.PERSISTENT and w.age_seconds == 12
    assert lt.walls(at(12), wall_book(None)) == ()


def test_wall_fates() -> None:
    key = (Side.BUY, D(9995))
    sold = {key: D(9995) * 150}
    assert run(tracker(), [(0, 9995, {}), (1, None, sold), (2, None, {})]) == [
        (K.APPEARED, 9995), (K.CONSUMED, 9995),
    ]  # fmt: skip
    # The trade report may arrive one sample after the book change.
    late = run(tracker(), [(0, 9995, {}), (1, None, {}), (2, None, sold)])
    assert late[-1] == (K.CONSUMED, 9995)
    assert run(tracker(), [(0, 9995, {}), (1, None, {}), (2, None, {})])[-1][0] is (
        K.RAPIDLY_CANCELLED
    )
    slow = run(tracker(), [(0, 9995, {}), (8, 9995, {}), (9, None, {}), (10, None, {})])
    assert slow[-1] == (K.CANCELLED, 9995)
    refill = run(tracker(), [(0, 9995, {}), (1, None, sold), (2, 9995, {})])
    assert refill[-1] == (K.REPLENISHED, 9995)


def test_wall_migration_is_linked_to_its_origin() -> None:
    lt = tracker()
    # Moved within one sample, so cancel and reappearance coincide.
    run(lt, [(0, 9995, {}), (1, 9993, {}), (2, 9993, {})])
    last = lt.events[-1]
    assert last.kind is K.MIGRATED and last.price == 9993 and last.moved_from == 9995


def test_leaving_the_visible_range_is_not_a_cancellation() -> None:
    lt = tracker()
    lt.sample(at(0), wall_book(9971), {})  # near the last visible bid (9970)
    b, a = ladder(10_005)  # the window moved up: 9971 is below its last bid
    lt.sample(at(1), view(b, a), {})
    lt.sample(at(2), view(b, a), {})
    assert [e.kind for e in lt.events] == [K.APPEARED]


def test_repeated_rapid_cancels_are_suspicious_but_moves_are_not() -> None:
    lt = tracker()
    for i in range(3):
        run(lt, [(10 * i, 9995, {}), (10 * i + 1, None, {}), (10 * i + 5, None, {})])
    assert lt.suspicious() == {Side.BUY: 3}
    moving = tracker()
    for t in range(20):  # one order re-quoted every second
        moving.sample(at(t), wall_book(9990 + t % 5), {})
    assert moving.suspicious() == {}


def test_liquidity_turnover_by_hand() -> None:
    lt = tracker()
    lt.sample(at(0), view([(100, 10), (99, 10), (98, 10)], [(101, 5), (102, 5)]), {})
    # bid 99: +5; bid 100: -4 (3 of it traded); bid 98 falls out of sight, 97 appears
    lt.sample(
        at(1), view([(100, 6), (99, 15), (98, 10)], [(101, 5), (102, 5)]),
        {(Side.BUY, D(100)): D(300)},
    )  # fmt: skip
    x = lt.turnover()
    assert x["bid_added_usdt"] == 495 and x["bid_removed_usdt"] == 400
    assert x["bid_replenishment"] == pytest.approx(495 / 400)
    assert x["bid_cancelled_share"] == pytest.approx(0.25)
    assert x["ask_removed_usdt"] == 0 and "ask_cancelled_share" not in x


# ==================================================== assessment and instability
def steady(until: int = 70, **over: Any) -> tuple[MicrostructureEngine, Feed]:
    e = engine(**over)
    f = Feed(e)
    f.start()
    f.calm(1, until)
    return e, f


def test_balanced_market_assessment() -> None:
    e, _ = steady()
    a = e.assess(SYM, at(70), SIZE)
    assert a.state is State.BALANCED and not a.reject_recommended
    assert a.spread_bps == pytest.approx(2) and a.imbalance == pytest.approx(-0.001, abs=1e-3)
    assert set(a.bid_depth_usdt) == {5, 10, 20} and a.est_slippage_bps == 0
    assert a.quality_score is not None and a.quality_score > 85
    # The long window is not covered: absent, not zero.
    assert a.cvd is None and a.buy_sell_ratio is None and "volume_acceleration" not in a.features
    assert [q.side for q in a.execution] == [Side.BUY, Side.SELL]


@pytest.mark.parametrize(
    ("buys", "sells", "state"), [(4, 1, State.BUY_PRESSURE), (1, 4, State.SELL_PRESSURE)]
)
def test_pressure_states(buys: int, sells: int, state: MicrostructureState) -> None:
    e = engine()
    f = Feed(e)
    f.start()
    f.calm(1, 70, buys, sells)
    a = e.assess(SYM, at(70), SIZE)
    assert a.state is state
    assert a.features["pressure"] == pytest.approx(
        0.4 * a.features["imbalance_mean"] + 0.6 * a.features["flow_short_delta"]
    )


def collapse(f: Feed, t: float) -> None:
    """Nine tenths of the bids near the price disappear."""
    assert f.book(t, bids=[(9999 - i, 1) for i in range(20)])


def test_depth_collapse_is_unstable_and_rejected() -> None:
    e, f = steady()
    collapse(f, 70)
    a = e.assess(SYM, at(70), SIZE)
    assert a.state is State.LIQUIDITY_UNSTABLE and a.reject_recommended
    assert "bid depth" in a.reasons[0] and "10%" in a.reasons[0]
    f.book(71, bids=[(9999 - i, 10) for i in range(20)])  # liquidity returns
    assert e.assess(SYM, at(75), SIZE).state is State.LIQUIDITY_UNSTABLE  # held for 10 s
    f.calm(76, 82)
    assert e.assess(SYM, at(82), SIZE).state is State.BALANCED


def test_spread_blow_out_is_unstable() -> None:
    e, f = steady(stability_band_bps=100)
    f.book(70, asks=[(10_001 + i, 0) for i in range(8)])  # spread 2 -> 10 bps
    a = e.assess(SYM, at(70), SIZE)
    assert a.state is State.LIQUIDITY_UNSTABLE and "spread" in a.reasons[0]
    # Same ratio, but tiny in absolute terms: not instability.
    e, f = steady(stability_band_bps=100, unstable_spread_min_bps=20)
    f.book(70, asks=[(10_001 + i, 0) for i in range(8)])
    assert e.assess(SYM, at(70), SIZE).state is not State.LIQUIDITY_UNSTABLE


def test_inadequate_execution_recommends_rejection() -> None:
    e, _ = steady()
    a = e.assess(SYM, at(70), D(1_000_000))  # twice the depth within 5 bps
    assert a.state is State.BALANCED and a.reject_recommended
    assert any("execution quality inadequate" in r for r in a.reasons)


def test_unavailable_when_missing_stale_or_delayed() -> None:
    e, _ = steady()
    assert e.assess("ETHUSDT", at(70), SIZE).state is State.DATA_UNAVAILABLE
    ok = e.assess(SYM, at(79), SIZE)
    stale = e.assess(SYM, at(79.5), SIZE)  # last book update at 69 s, limit 10 s
    assert ok.book_synchronised and not stale.book_synchronised
    assert "stale" in stale.reasons[0]
    for delay in (6, -6):
        late = engine()
        late.on_book(snap(*ladder(), delay=delay))
        assert "timestamp" in late.assess(SYM, at(0), SIZE).reasons[0]


def test_quiet_or_silent_trade_stream_is_unavailable() -> None:
    e = engine()
    f = Feed(e)
    f.start()
    for t in range(1, 200):
        f.book(t)
        if t < 11:
            e.on_trades([trade("BUY", 10_000, "0.1", t)])
    few = e.assess(SYM, at(199), SIZE)
    assert few.state is State.DATA_UNAVAILABLE and "last trade" in few.unavailable_inputs[0]
    e2, _ = steady(min_trades=500)
    assert "500 needed" in e2.assess(SYM, at(70), SIZE).unavailable_inputs[0]


def test_queries_cannot_look_back_and_messages_cannot_go_back() -> None:
    e, f = steady()
    with pytest.raises(ValueError, match="was applied"):
        e.assess(SYM, at(60), SIZE)
    with pytest.raises(ValueError, match="before"):
        f.book(50)


def test_real_recording_never_yields_a_state_before_warm_up() -> None:
    with_state = 0
    rp = Replay(RECORDED, micro_cfg(), data_cfg())
    try:
        while (t := rp.step()) is not None:
            a = rp.engine.assess("ETHUSDT", t, SIZE)
            with_state += a.state is not State.DATA_UNAVAILABLE
        assert with_state == 0 and rp.engine.assess("ETHUSDT", t or rp.now, SIZE)  # type: ignore[arg-type]
        assert rp.live.stats.parse_errors == rp.live.stats.book_desyncs == 0
    finally:
        rp.close()


# ====================================================== BTC live stress (D-039)
def test_liquidation_spike_and_unavailability() -> None:
    e, _ = steady(310)
    calm = e.stress(SYM, at(310))
    assert calm.liquidation_spike is False and calm.liquidity_deteriorating is False
    e.on_liquidations([liquidation("BUY", "9900", "150", 310)])  # 1.485m USDT, longs
    hit = e.stress(SYM, at(310))
    assert hit.liquidation_spike and hit.long_liquidations_usdt == 1_485_000
    assert hit.short_liquidations_usdt == 0
    early, _ = steady(100)
    assert early.stress(SYM, at(100)).liquidation_spike is None  # window not covered
    unsubscribed = engine(liquidations=())
    assert unsubscribed.stress(SYM, at(0)).liquidation_spike is None
    assert unsubscribed.stress(SYM, at(0)).liquidity_deteriorating is None


def test_unstable_book_is_reported_as_stress() -> None:
    e, f = steady()
    collapse(f, 70)
    assert e.stress(SYM, at(70)).liquidity_deteriorating is True


def test_liquidation_parser_on_a_recorded_message() -> None:
    msg = {
        "topic": "allLiquidation.NEARUSDT", "type": "snapshot", "ts": 1797884359982,
        "data": [{"T": 1797884359782, "s": "NEARUSDT", "S": "Buy", "v": "128.2", "p": "2.1500"}],
    }  # fmt: skip
    (e,) = bp.parse_liquidations(msg, at(0))
    assert e.liquidated_side is Side.BUY and e.size == D("128.2")
    msg["data"][0]["S"] = "Long"  # type: ignore[index]
    with pytest.raises(bp.ParseError):
        bp.parse_liquidations(msg, at(0))


# ================================================ breakout / pullback confirmation
LEVEL = D(100)
BREAKOUT_LEVEL = D(9990)


def bars(closes: list[tuple[float, float, float, float, float]]) -> Any:
    flat = [(99.0, 99.5, 98.5, 99.0, 10.0)] * 40
    rows = [candle(i, *r) for i, r in enumerate(flat + closes)]
    return analyse(Bars.from_candles(rows), quant_cfg())


BREAK = (99.0, 101.2, 99.0, 101.0, 30.0)  # body +2, ATR 1, volume 3x


def end(a: Any) -> datetime:
    return a.bars.close_time(len(a.bars) - 1)  # type: ignore[no-any-return]


def test_candle_evidence_by_hand() -> None:
    a = bars([BREAK, (101.0, 101.5, 100.6, 100.8, 15.0)])
    e = candle_evidence(a, Direction.LONG, LEVEL, end(a), micro_cfg())
    assert e.missing is e.failure is None and e.bars_since == 1
    assert e.body_atr == pytest.approx(2.0)
    assert e.relative_volume == pytest.approx(3.0)
    assert e.extreme == 101.5 and e.pullback_volume_ratio == pytest.approx(0.5)
    down = bars([(99.0, 99.0, 96.8, 97.0, 30.0)])
    s = candle_evidence(down, Direction.SHORT, D(98), end(down), micro_cfg())
    assert s.body_atr == pytest.approx(2.0) and s.extreme == 96.8


def test_candle_evidence_is_point_in_time_and_fails_closed() -> None:
    a = bars([BREAK, (101.0, 101.5, 100.6, 100.8, 15.0), (100.8, 100.9, 99.0, 99.2, 40.0)])
    cfg, tf = micro_cfg(), a.bars.timeframe.duration
    early = candle_evidence(a, Direction.LONG, LEVEL, end(a) - tf, cfg)
    cut = analyse(a.bars.head(len(a.bars) - 1), quant_cfg())
    assert early == candle_evidence(cut, Direction.LONG, LEVEL, end(a) - tf, cfg)
    assert "not beyond" in str(candle_evidence(a, Direction.LONG, LEVEL, end(a), cfg).failure)
    assert "recent candles" in str(
        candle_evidence(a, Direction.LONG, LEVEL, end(a) + tf, cfg).missing
    )
    assert candle_evidence(a, Direction.LONG, LEVEL, START, cfg).missing == "closed candles"
    old = bars([BREAK] + [(101.0, 101.2, 100.8, 101.0, 10.0)] * 14)
    assert "no close through" in str(
        candle_evidence(old, Direction.LONG, LEVEL, end(old), cfg).failure
    )
    young = analyse(
        Bars.from_candles([candle(0, 99, 99, 98, 99), candle(1, 99, 102, 99, 101)]), quant_cfg()
    )
    assert "warm-up" in str(candle_evidence(young, Direction.LONG, LEVEL, end(young), cfg).missing)


def warm(buys: int = 4, sells: int = 1) -> tuple[MicrostructureEngine, Feed]:
    e = engine()
    f = Feed(e)
    f.start()
    for t in range(1, 310):  # rising price, so buying is not absorbed
        f.book(t)
        price = 10_000 + (1 if buys > sells else -1) * t / 10
        side = ["BUY"] * buys + ["SELL"] * sells
        e.on_trades([trade(s, price, "0.1", t + 0.5, f"{t}-{i}") for i, s in enumerate(side)])
    return e, f


GOOD = CandleEvidence(at(310), body_atr=2.0, relative_volume=3.0, extreme=10_030.0)


def check(
    micro: MicrostructureAssessment,
    ev: CandleEvidence = GOOD,
    setup: SetupKind = SetupKind.BREAKOUT,
    d: Direction = Direction.LONG,
    level: Decimal = BREAKOUT_LEVEL,
) -> EntryConfirmation:
    return confirm(setup, d, level, ev, micro, micro_cfg(), load_config().config.pullback)


@pytest.fixture(scope="module")
def buying() -> MicrostructureAssessment:
    e, _ = warm()
    a = e.assess(SYM, at(310), SIZE)
    assert a.state is State.BUY_PRESSURE and "exhaustion" not in a.features
    return a


def test_breakout_with_flow_is_confirmed(buying: MicrostructureAssessment) -> None:
    c = check(buying)
    assert c.verdict is ConfirmationVerdict.CONFIRMED
    assert set(c.components) == {
        "displacement", "relative_volume", "imbalance", "aggressive_flow", "cvd",
        "spread_behaviour", "liquidity_stability", "execution_cost",
    }  # fmt: skip
    x = c.components
    assert x["displacement"] == x["relative_volume"] == x["liquidity_stability"] == 1
    assert x["aggressive_flow"] == pytest.approx(0.8)  # delta 0.6
    w = micro_cfg().weights
    total = sum(float(getattr(w, k)) for k in x)
    assert total == pytest.approx(0.85)  # pullback quality does not apply
    assert c.score == pytest.approx(
        100 * sum(float(getattr(w, k)) * v for k, v in x.items()) / total
    )
    assert "does not approve" in c.reasons[-1]


def test_same_market_does_not_confirm_a_short(buying: MicrostructureAssessment) -> None:
    ev = CandleEvidence(at(310), body_atr=2.0, relative_volume=3.0, extreme=9_990.0)
    c = check(buying, ev, d=Direction.SHORT, level=D(10_010))
    assert c.verdict is ConfirmationVerdict.NOT_CONFIRMED
    assert any("BUY_PRESSURE against SHORT" in r for r in c.reasons)


def test_one_market_never_confirms_both_directions() -> None:
    e = engine()
    f = Feed(e)
    f.start()
    f.calm(1, 310)  # as much buying as selling
    a = e.assess(SYM, at(310), SIZE)
    assert a.state is State.BALANCED and abs(a.features["pressure"]) < 0.01
    long = check(a)
    short = check(a, d=Direction.SHORT, level=D(10_010))
    assert long.score is not None and long.score > 60  # good candles alone are not enough
    verdicts = [long.verdict, short.verdict]
    assert verdicts.count(ConfirmationVerdict.CONFIRMED) <= 1
    assert any("does not lean" in r for c in (long, short) for r in c.reasons)


def test_pullback_quality_rules(buying: MicrostructureAssessment) -> None:
    def pull(**over: Any) -> EntryConfirmation:
        base = {"body_atr": 2.0, "relative_volume": 3.0, "extreme": 10_030.09, "bars_since": 2}
        ev = CandleEvidence(at(310), **{**base, "pullback_volume_ratio": 0.4, **over})
        return check(buying, ev, SetupKind.PULLBACK)

    good = pull()  # mid 10,000: retraced 0.30%, the reference depth
    assert good.verdict is ConfirmationVerdict.CONFIRMED
    assert good.components["pullback_quality"] == pytest.approx(0.8, abs=1e-3)
    heavy = pull(pullback_volume_ratio=2.0)
    assert heavy.components["pullback_quality"] == pytest.approx(0.5, abs=1e-3)
    for extreme in (10_005.0, 10_100.0):  # 0.05% and 1%: outside 0.15-0.60
        c = pull(extreme=extreme)
        assert c.verdict is ConfirmationVerdict.NOT_CONFIRMED
        assert any("outside" in r for r in c.reasons)
    ev = CandleEvidence(at(310), body_atr=2.0, relative_volume=3.0, extreme=10_030.0, bars_since=2)
    lost = check(buying, ev, SetupKind.PULLBACK, level=D(10_010))
    assert any("back through" in r for r in lost.reasons)


def test_pullback_depth_score() -> None:
    p = load_config().config.pullback
    xs = [(0.1, 0), (0.15, 0.5), (0.225, 0.75), (0.3, 1), (0.45, 0.75), (0.6, 0.5), (0.61, 0)]
    for depth, want in xs:
        assert pullback_depth_score(depth, p) == pytest.approx(want)


def test_old_or_failed_breakout_is_not_confirmed(buying: MicrostructureAssessment) -> None:
    old = check(
        buying, CandleEvidence(at(310), body_atr=2, relative_volume=3, extreme=10_030, bars_since=3)
    )
    assert old.verdict is ConfirmationVerdict.NOT_CONFIRMED and "3 bars old" in old.reasons[1]
    failed = check(buying, CandleEvidence(at(310), failure="last close is not beyond the level"))
    assert failed.verdict is ConfirmationVerdict.NOT_CONFIRMED
    assert failed.components["displacement"] == 0


def test_unstable_liquidity_rejects_the_entry() -> None:
    e, f = warm()
    collapse(f, 310)
    c = check(e.assess(SYM, at(310), SIZE))
    assert c.verdict is ConfirmationVerdict.REJECTED and c.score == 0
    assert c.microstructure_state is State.LIQUIDITY_UNSTABLE


def test_missing_inputs_make_confirmation_unavailable(buying: MicrostructureAssessment) -> None:
    e, _ = steady()  # state available, five-minute CVD not yet
    a = e.assess(SYM, at(70), SIZE)
    ev = CandleEvidence(at(70), body_atr=2, relative_volume=3, extreme=10_030)
    c = check(a, ev)
    assert c.verdict is ConfirmationVerdict.UNAVAILABLE and "CVD" in c.unavailable_inputs[0]
    c = check(buying, CandleEvidence(at(310), missing="closed candles"))
    assert c.verdict is ConfirmationVerdict.UNAVAILABLE and c.score is None
    none = engine().assess(SYM, at(310), SIZE)
    assert check(none).verdict is ConfirmationVerdict.UNAVAILABLE
    with pytest.raises(ValueError, match="same moment"):
        check(buying, ev)


def test_exhausted_flow_is_no_support() -> None:
    e = engine()
    f = Feed(e)
    f.start()
    f.calm(1, 310, 4, 1)  # strong buying, price pinned: absorption
    a = e.assess(SYM, at(310), SIZE)
    assert a.features["exhaustion"] == 1
    c = check(a)
    assert c.components["aggressive_flow"] == c.components["cvd"] == 0.5
    assert any("exhaustion" in r for r in c.reasons)


# ===================================================== contracts and independence
def test_contract_rules() -> None:
    base: dict[str, Any] = {"symbol": SYM, "as_of": at(0), "reasons": ["x"]}
    with pytest.raises(ValidationError, match="recommend rejection"):
        MicrostructureAssessment(**base, state=State.LIQUIDITY_UNSTABLE, book_synchronised=True)
    with pytest.raises(ValidationError, match="book metrics"):
        MicrostructureAssessment(
            **base, state=State.DATA_UNAVAILABLE, book_synchronised=False, spread_bps=1
        )
    ex: dict[str, Any] = {**base, "side": "BUY", "notional_usdt": 5, "levels_used": 1}
    with pytest.raises(ValidationError, match="if and only if"):
        ExecutionQuality(**ex, spread_cost_bps=1, complete=True, adequate=False)
    with pytest.raises(ValidationError, match="never adequate"):
        ExecutionQuality(**ex, spread_cost_bps=1, complete=False, adequate=True)
    ec: dict[str, Any] = {
        **base, "setup": "BREAKOUT", "direction": "LONG", "breakout_level": 5,
    }  # fmt: skip
    with pytest.raises(ValidationError, match="never confirm"):
        EntryConfirmation(
            **ec, verdict="CONFIRMED", score=90, microstructure_state="LIQUIDITY_UNSTABLE"
        )
    with pytest.raises(ValidationError, match="name the missing"):
        EntryConfirmation(
            **ec, verdict="UNAVAILABLE", score=None, microstructure_state="DATA_UNAVAILABLE"
        )


def test_no_approval_size_or_leverage_fields() -> None:
    banned = ("approve", "leverage", "quantity", "position", "risk")
    for c in (MicrostructureAssessment, EntryConfirmation, LiveStress, ExecutionQuality):
        assert not [f for f in c.model_fields if any(b in f for b in banned)]


def test_books_cannot_be_built_from_candles() -> None:
    """Only confirmation.py may see candles, and it only reads a finished assessment."""
    src = Path(__file__).parents[1] / "src/btcbot/microstructure"
    for path in src.glob("*.py"):
        names = {
            a.name
            for n in ast.walk(ast.parse(path.read_text()))
            if isinstance(n, ast.ImportFrom)
            for a in n.names
        }
        if names & {"Candle", "Bars", "Analysis", "analyse"}:
            assert path.name == "confirmation.py"
            assert not names & {"LocalBook", "BookView", "OrderBookSnapshot", "OrderBookUpdate"}


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"pressure_weight_flow": "0.5"}, "sum to exactly 1"),
        ({"flow_short_seconds": 300}, "shorter"),
        ({"min_history_seconds": 301}, "exceeds"),
        ({"imbalance_window_seconds": 301}, "exceeds"),
        ({"sample_interval_ms": 1000, "min_history_seconds": 1}, "faster"),
        ({"wall_rapid_cancel_seconds": 30}, "persistence"),
        ({"liquidation_window_seconds": 301}, "too long"),
        ({"orderbook_depth": 500}, "50, 200 or 1000"),
    ],
)
def test_config_rejects_inconsistent_values(over: dict[str, Any], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        micro_cfg(**over)


# ==================================== recording, replay and missing history
def _message(t: float, u: int, kind: str = "delta") -> dict[str, Any]:
    b, a = ladder()
    full = kind == "snapshot"
    return _raw(
        kind, u, int((at(t) - timedelta(milliseconds=70)).timestamp() * 1000),
        [[str(p), q] for p, q in b] if full else [], [[str(p), q] for p, q in a] if full else [],
    )  # fmt: skip


def _trade_message(t: float) -> dict[str, Any]:
    ms = int(at(t).timestamp() * 1000)
    row = {"T": ms, "s": SYM, "v": "0.1", "p": "10000", "BT": False}
    return {
        "topic": f"publicTrade.{SYM}", "type": "snapshot", "ts": ms,
        "data": [{**row, "S": s, "i": f"{t}{s}"} for s in ("Buy", "Sell")],
    }  # fmt: skip


@pytest.fixture
def tape(tmp_path: Path) -> Path:
    """Recorded from 0 to 80 s and, after an outage, from 200 to 290 s."""
    path = tmp_path / "tape.jsonl.gz"
    with Recorder(path, build_topics([SYM], [], 200, liquidations=True)) as rec:
        for lo, hi in ((0, 80), (200, 290)):
            if lo:
                rec(None, at(lo))
            for i, t in enumerate(range(lo, hi)):
                rec(_message(t, 10 + i, "delta" if i else "snapshot"), at(t))
                rec(_trade_message(t), at(t))
                rec({"topic": f"tickers.{SYM}"}, at(t))  # not an order-flow topic
        assert rec.messages == 2 * (80 + 90)
    return path


def test_unrecorded_moments_are_unavailable(tape: Path) -> None:
    moments = [-5, 30, 75, 120, 199, 230, 285, 400]
    got = replay_at(
        tape, micro_cfg(), data_cfg(), [at(t) for t in moments],
        lambda e, t: e.assess(SYM, t, SIZE),
    )  # fmt: skip
    states = {t: a.state for t, a in zip(moments, got, strict=True)}
    assert states == {
        -5: State.DATA_UNAVAILABLE,  # before the recording
        30: State.DATA_UNAVAILABLE,  # warm-up
        75: State.BALANCED,
        120: State.DATA_UNAVAILABLE,  # inside the outage
        199: State.DATA_UNAVAILABLE,
        230: State.DATA_UNAVAILABLE,  # warm-up starts again after it
        285: State.BALANCED,
        400: State.DATA_UNAVAILABLE,  # after the end
    }
    assert "no order-book data" in got[0].reasons[0]
    assert "stale" in got[3].reasons[0]


def test_later_messages_never_change_an_earlier_assessment(tape: Path, tmp_path: Path) -> None:
    times = [at(t) for t in range(60, 80, 3)]
    ask = lambda e, t: (e.assess(SYM, t, SIZE), e.stress(SYM, t))  # noqa: E731
    full = replay_at(tape, micro_cfg(), data_cfg(), times, ask)
    lines = gzip.open(tape, "rt").readlines()  # noqa: SIM115
    for t, want in zip(times, full, strict=True):
        cut = tmp_path / f"cut{t.timestamp()}.gz"
        us = int(t.timestamp() * 1_000_000)
        keep = lines[:1] + [x for x in lines[1:] if json.loads(x)["rx"] <= us]
        with gzip.open(cut, "wt") as f:
            f.writelines(keep)
        assert replay_at(cut, micro_cfg(), data_cfg(), [t], ask) == [want]


def test_truncated_file_is_read_up_to_the_cut(tmp_path: Path) -> None:
    raw = RECORDED.read_bytes()
    cut = tmp_path / "crash.gz"
    cut.write_bytes(raw[: len(raw) // 2])
    n, total = len(list(read(cut)[1])), len(list(read(RECORDED)[1]))
    assert 0 < n < total


def test_recording_errors(tmp_path: Path) -> None:
    path = tmp_path / "x.gz"
    Recorder(path, ["orderbook.200.BTCUSDT"]).close()
    with pytest.raises(FileExistsError):
        Recorder(path, [])
    for name, text in (("a.gz", "{}\n"), ("b.gz", "[1]\n"), ("c.gz", "")):
        with gzip.open(tmp_path / name, "wt") as f:
            f.write(text)
        with pytest.raises(RecordingError):
            read(tmp_path / name)
    (tmp_path / "plain").write_text("no gzip")
    with pytest.raises(RecordingError):
        read(tmp_path / "plain")
    empty = tmp_path / "empty.gz"
    Recorder(empty, ["tickers.BTCUSDT"]).close()
    with pytest.raises(RecordingError, match="no order-flow"):
        Replay(empty, micro_cfg(), data_cfg())


def test_replay_times_must_ascend(tape: Path) -> None:
    with pytest.raises(ValueError, match="ascending"):
        replay_at(tape, micro_cfg(), data_cfg(), [at(5), at(1)], lambda e, t: t)


def test_cli_replay(tape: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["replay", "--file", str(tape), "--step", "5"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out[SYM]["states"]["BALANCED"] > 0
    assert out[SYM]["states"]["DATA_UNAVAILABLE"] > 0
    assert main(["replay", "--file", str(tape), "--at", at(120).isoformat()]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out[SYM]["states"] == {"DATA_UNAVAILABLE": 1}


def test_default_size_is_the_largest_the_risk_limits_allow() -> None:
    assert largest_notional(load_config().config) == 2000  # 2,000 x 20% x 5


def test_features_are_finite(buying: MicrostructureAssessment) -> None:
    assert all(math.isfinite(v) for v in buying.features.values())
    assert isinstance(buying.model_dump_json(), str)
