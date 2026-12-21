"""Real-time microstructure state per symbol and its assessment (spec §13).

The engine receives normalised messages (live, or replayed from a recording)
and answers ``assess(symbol, now, notional)``. It fails closed: a missing,
unsynchronised, stale, delayed or not yet warmed-up input gives
DATA_UNAVAILABLE. It never estimates a book.

The result is context. It can recommend rejection but cannot approve, size or
lever a trade.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from btcbot.config.models import DataConfig, MicrostructureConfig
from btcbot.contracts.analysis import (
    ExecutionQuality,
    LiveStress,
    MicrostructureAssessment,
    MicrostructureState,
)
from btcbot.contracts.common import Side
from btcbot.contracts.market import (
    LiquidationEvent,
    OrderBookSnapshot,
    OrderBookUpdate,
    PublicTrade,
)
from btcbot.microstructure import metrics as m
from btcbot.microstructure.book import BookView, LocalBook
from btcbot.microstructure.execution import evaluate
from btcbot.microstructure.flow import FlowState, TradeFlow
from btcbot.microstructure.liquidity import LiquidityTracker, Stability, WallEventKind

State = MicrostructureState
OPPOSITE = {Side.BUY: Side.SELL, Side.SELL: Side.BUY}


class SymbolState:
    def __init__(self, symbol: str, cfg: MicrostructureConfig) -> None:
        self.book = LocalBook(symbol)
        self.flow = TradeFlow(cfg)
        self.liquidity = LiquidityTracker(cfg)
        self.traded: dict[tuple[Side, Decimal], Decimal] = {}  # since the last sample
        self.liquidations: deque[LiquidationEvent] = deque()
        self.liquidations_since: datetime | None = None
        self.last_at: datetime | None = None

    def reset(self, reason: str) -> None:
        self.book.reset(reason)
        self.flow.reset()
        self.liquidity.reset()
        self.traded.clear()
        self.liquidations.clear()
        self.liquidations_since = self.last_at = None


class MicrostructureEngine:
    """Implements ``btcbot.data.live.MarketObserver``.

    ``liquidation_symbols``: symbols with an accepted ``allLiquidation``
    subscription. Silence on that stream is normal, so whether it is available
    cannot be inferred from messages.
    """

    def __init__(
        self,
        cfg: MicrostructureConfig,
        data: DataConfig,
        liquidation_symbols: Collection[str] = (),
    ) -> None:
        self.cfg = cfg
        self.book_stale = timedelta(seconds=float(data.orderbook_stale_after_seconds))
        self.trade_stale = timedelta(seconds=float(data.trade_stale_after_seconds))
        self.max_delay = timedelta(seconds=float(cfg.max_feed_delay_seconds))
        self.liquidation_symbols = frozenset(liquidation_symbols)
        self.symbols: dict[str, SymbolState] = {}

    def _state(self, symbol: str, at: datetime) -> SymbolState:
        s = self.symbols.get(symbol)
        if s is None:
            s = self.symbols[symbol] = SymbolState(symbol, self.cfg)
        if s.last_at is not None and at < s.last_at:
            raise ValueError(f"{symbol}: message received at {at} before {s.last_at}")
        s.last_at = at
        if s.liquidations_since is None:
            s.liquidations_since = at
        return s

    # ------------------------------------------------------------ observer
    def on_book(self, book: OrderBookSnapshot | OrderBookUpdate) -> bool:
        at = book.ingest_ts
        s = self._state(book.symbol, at)
        if isinstance(book, OrderBookSnapshot):
            # Not a market change: history across a replaced book is meaningless.
            s.liquidity.reset()
            s.traded.clear()
        if not s.book.apply(book):
            s.liquidity.reset()
            s.traded.clear()
            return False
        if s.liquidity.due(at):
            view = s.book.view()
            assert view is not None
            s.liquidity.sample(at, view, s.traded)
            s.traded.clear()
        return True

    def on_trades(self, trades: Sequence[PublicTrade]) -> None:
        for symbol in {t.symbol for t in trades}:
            batch = [t for t in trades if t.symbol == symbol]
            s = self._state(symbol, batch[0].ingest_ts)
            for p in s.flow.add(batch):
                key = (OPPOSITE[p.side], p.price)  # a taker buy consumes resting asks
                s.traded[key] = s.traded.get(key, Decimal(0)) + p.notional

    def on_liquidations(self, events: Sequence[LiquidationEvent]) -> None:
        for e in events:
            s = self._state(e.symbol, e.ingest_ts)
            s.liquidations.append(e)
            cut = e.ingest_ts - timedelta(seconds=self.cfg.liquidation_window_seconds)
            while s.liquidations[0].ingest_ts <= cut:
                s.liquidations.popleft()

    def on_lost(self, kind: str, symbol: str, at: datetime) -> None:
        s = self._state(symbol, at)
        if kind == "orderbook":
            s.book.invalidate("an order-book message was dropped")
            s.liquidity.reset()
            s.traded.clear()
        elif kind == "publicTrade":
            s.flow.reset()
        else:
            s.liquidations.clear()
            s.liquidations_since = at

    def on_disconnect(self) -> None:
        for s in self.symbols.values():
            s.reset("reconnected: waiting for a new snapshot")

    # ------------------------------------------------------------- queries
    def book(self, symbol: str, now: datetime) -> tuple[BookView | None, str]:
        """The book if it is synchronised and fresh at ``now``, else the reason."""
        s = self.symbols.get(symbol)
        if s is None:
            return None, f"no order-book data for {symbol}"
        if s.last_at is not None and now < s.last_at:
            raise ValueError(f"assessment at {now} but data up to {s.last_at} was applied")
        view = s.book.view()
        if view is None:
            return None, f"order book not synchronised: {s.book.reason}"
        age = now - view.received_at
        if age > self.book_stale:
            return None, f"order book stale: last update {age.total_seconds():.1f} s ago"
        delay = view.received_at - view.source_ts
        if abs(delay) > self.max_delay:
            return None, (
                f"order book arrived {delay.total_seconds():+.1f} s after its exchange "
                "timestamp: delayed feed or wrong local clock"
            )
        return view, "ok"

    def flow(self, symbol: str, now: datetime) -> tuple[FlowState, str | None]:
        """Trade flow at ``now`` and, if unusable, why."""
        s = self.symbols.get(symbol)
        if s is None or s.flow.last_at is None:
            return FlowState(0.0, 0), "trade flow (no trades received)"
        st = s.flow.state(now)
        silent = now - s.flow.last_at
        if silent > self.trade_stale:
            return FlowState(0.0, 0), f"trade flow (last trade {silent.total_seconds():.0f} s ago)"
        if st.short is None:
            need = self.cfg.flow_short_seconds
            return st, f"trade flow ({st.coverage_seconds:.0f} of {need} s collected)"
        if st.trades < self.cfg.min_trades:
            return st, f"trade flow ({st.trades} trades, {self.cfg.min_trades} needed)"
        return st, None

    def stress(self, symbol: str, now: datetime) -> LiveStress:
        """Order-book and liquidation stress; None where the input is unavailable."""
        cfg, reasons = self.cfg, []
        view, why = self.book(symbol, now)
        s = self.symbols.get(symbol)
        shaky: bool | None = None
        if s is not None and view is not None:
            st = s.liquidity.stability(now)
            if st.unstable:
                shaky = True
                reasons.append(f"{symbol} liquidity deteriorating: " + "; ".join(st.reasons))
            elif st.ready:
                shaky = False
            else:
                reasons.append("liquidity history still building")
        else:
            reasons.append(why)
        secs = cfg.liquidation_window_seconds
        window = timedelta(seconds=secs)
        spike = longs = shorts = None
        flow_ok = s is not None and view is not None and s.flow.covers(now, secs)
        since = s.liquidations_since if s is not None else None
        if symbol not in self.liquidation_symbols:
            reasons.append("liquidation stream not subscribed")
        elif s is None or not flow_ok or since is None or now - since < window:
            reasons.append(f"liquidation window of {secs} s not covered yet")
        else:
            recent = [e for e in s.liquidations if now - window < e.ingest_ts <= now]
            by = {
                side: sum(
                    (e.size * e.bankruptcy_price for e in recent if e.liquidated_side is side),
                    Decimal(0),
                )
                for side in (Side.BUY, Side.SELL)
            }
            longs, shorts = by[Side.BUY], by[Side.SELL]
            traded = s.flow.traded_since(now - window)
            total = longs + shorts
            spike = total >= cfg.liquidation_min_usdt and (
                total >= traded * cfg.liquidation_volume_share
            )
            reasons.append(
                f"{symbol} liquidations in {secs} s: longs {longs:.0f}, shorts {shorts:.0f} USDT "
                f"(at bankruptcy prices) against {traded:.0f} USDT traded"
            )
        return LiveStress(
            symbol=symbol,
            as_of=now,
            liquidity_deteriorating=shaky,
            liquidation_spike=spike,
            long_liquidations_usdt=longs,
            short_liquidations_usdt=shorts,
            reasons=tuple(reasons),
        )

    # ---------------------------------------------------------- assessment
    def assess(self, symbol: str, now: datetime, notional: Decimal) -> MicrostructureAssessment:
        view, why = self.book(symbol, now)
        if view is None:
            return MicrostructureAssessment(
                symbol=symbol,
                as_of=now,
                state=State.DATA_UNAVAILABLE,
                book_synchronised=False,
                unavailable_inputs=("order book",),
                reasons=(why,),
            )
        s, cfg = self.symbols[symbol], self.cfg
        stab = s.liquidity.stability(now)
        flow, flow_missing = self.flow(symbol, now)
        execution = tuple(evaluate(view, x, notional, now, cfg) for x in (Side.BUY, Side.SELL))
        slips = [q.slippage_bps for q in execution if q.slippage_bps is not None]
        imb = s.liquidity.mean_imbalance(now)
        features = self._features(s, view, flow, stab, now)
        missing, reasons = [], []
        if not stab.ready:
            missing.append(
                f"liquidity history ({stab.history_seconds:.0f} of "
                f"{cfg.min_history_seconds} s collected)"
            )
        if flow_missing:
            missing.append(flow_missing)

        state, score = State.DATA_UNAVAILABLE, None
        if stab.unstable:
            state = State.LIQUIDITY_UNSTABLE
            reasons.append("liquidity unstable: " + "; ".join(stab.reasons))
        elif missing or flow.short is None or imb is None:
            reasons.append("not enough data for a state: " + "; ".join(missing))
        else:
            w_imb, w_flow = float(cfg.pressure_weight_imbalance), float(cfg.pressure_weight_flow)
            pressure = w_imb * imb + w_flow * flow.short.delta
            features["pressure"] = pressure
            at = float(cfg.pressure_at)
            state = (
                State.BUY_PRESSURE
                if pressure >= at
                else State.SELL_PRESSURE
                if pressure <= -at
                else State.BALANCED
            )
            reasons.append(
                f"pressure {pressure:+.2f} = {w_imb} x imbalance {imb:+.2f} "
                f"+ {w_flow} x flow {flow.short.delta:+.2f} -> {state.value}"
            )
        if state is not State.DATA_UNAVAILABLE:
            score = self._quality(m.spread_bps(view), execution, stab)
        if flow.exhaustion is not None:
            who = "buyers" if flow.exhaustion.direction > 0 else "sellers"
            reasons.append(f"possible exhaustion of {who} ({flow.exhaustion.kind})")
        suspicious = s.liquidity.suspicious()
        if suspicious:
            features["suspicious_sides"] = float(len(suspicious))
        for side, n in suspicious.items():
            name = "bid" if side is Side.BUY else "ask"
            reasons.append(
                f"suspicious: {n} large {name} orders withdrawn within "
                f"{cfg.wall_rapid_cancel_seconds} s; this pattern does not prove spoofing"
            )
        poor = [r for q in execution if not q.adequate for r in q.reasons]
        reasons += [f"execution quality inadequate: {r}" for r in poor]
        return MicrostructureAssessment(
            symbol=symbol,
            as_of=now,
            state=state,
            book_synchronised=True,
            mid_price=view.mid,
            quality_score=score,
            spread_bps=m.spread_bps(view),
            bid_depth_usdt={n: m.depth_usdt(view.bids, n) for n in m.DEPTH_LEVELS},
            ask_depth_usdt={n: m.depth_usdt(view.asks, n) for n in m.DEPTH_LEVELS},
            imbalance=m.imbalance(view, cfg.imbalance_levels),
            cvd=flow.long.cvd if flow.long is not None else None,
            buy_sell_ratio=flow.buy_sell_ratio,
            est_slippage_bps=max(slips) if len(slips) == len(execution) else None,
            notional_usdt=notional,
            execution=execution,
            walls=s.liquidity.walls(now, view),
            reject_recommended=stab.unstable or bool(poor),
            features=features,
            unavailable_inputs=tuple(missing),
            reasons=tuple(reasons),
        )

    def _quality(
        self, spread: float, execution: Sequence[ExecutionQuality], stab: Stability
    ) -> float:
        """0-100, equal parts spread, slippage, size against depth, and stability."""
        cfg = self.cfg

        def room(value: float | None, limit: Decimal) -> float:
            return 0.0 if value is None else max(0.0, 1.0 - value / float(limit))

        parts = (
            room(spread, cfg.max_spread_bps),
            min(room(q.slippage_bps, cfg.max_slippage_bps) for q in execution),
            min(room(q.depth_share, cfg.max_depth_share) for q in execution),
            stab.score,
        )
        return 100.0 * sum(parts) / len(parts)

    @staticmethod
    def _features(
        s: SymbolState, view: BookView, flow: FlowState, stab: Stability, now: datetime
    ) -> dict[str, float]:
        f: dict[str, float] = {
            "book_age_ms": (now - view.received_at).total_seconds() * 1000,
            "feed_delay_ms": (view.received_at - view.source_ts).total_seconds() * 1000,
            "bid_concentration_20": m.concentration(view.bids, 20),
            "ask_concentration_20": m.concentration(view.asks, 20),
            "flow_coverage_s": flow.coverage_seconds,
            "session_cvd_usdt": float(s.flow.session_cvd),
            **s.liquidity.turnover(),
        }
        for n in m.DEPTH_LEVELS:
            f[f"imbalance_{n}"] = m.imbalance(view, n)
        mean = s.liquidity.mean_imbalance(now)
        optional = {
            "imbalance_mean": mean,
            "spread_vs_median": stab.spread_ratio,
            "bid_depth_vs_median": stab.band_ratio.get(Side.BUY),
            "ask_depth_vs_median": stab.band_ratio.get(Side.SELL),
            "volume_acceleration": flow.acceleration,
            "median_trade_usdt": None if flow.median_trade is None else float(flow.median_trade),
            "p90_trade_usdt": None if flow.p90_trade is None else float(flow.p90_trade),
            "max_trade_usdt": None if flow.max_trade is None else float(flow.max_trade),
            "large_trade_share": flow.large_share,
        }
        for name, w in (("short", flow.short), ("long", flow.long)):
            if w is not None:
                f[f"flow_{name}_buy_usdt"] = float(w.buy)
                f[f"flow_{name}_sell_usdt"] = float(w.sell)
                f[f"flow_{name}_delta"] = w.delta
                f[f"flow_{name}_move_bps"] = w.move_bps
                f[f"flow_{name}_trades"] = float(w.trades)
        if flow.exhaustion is not None:
            f["exhaustion"] = float(flow.exhaustion.direction)
        for (side, kind), n in s.liquidity.wall_counts().items():
            if kind is not WallEventKind.APPEARED:
                f[f"{'bid' if side is Side.BUY else 'ask'}_walls_{kind.value.lower()}"] = float(n)
        for side, n in s.liquidity.withdrawn().items():
            f[f"{'bid' if side is Side.BUY else 'ask'}_walls_withdrawn"] = float(n)
        f.update({k: v for k, v in optional.items() if v is not None})
        return f
