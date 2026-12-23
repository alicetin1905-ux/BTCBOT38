"""Step 2 input: stored bars as market steps, with a pessimistic slippage and contract steps.

Nothing is taken from the future: the slippage of a step uses only bars before it, and
the contract steps only candles closed before the moment they are asked for.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from btcbot.config.models import AppConfig
from btcbot.contracts.common import Timeframe
from btcbot.contracts.market import Instrument
from btcbot.contracts.paper import MarketStep
from btcbot.quant.series import Bars
from btcbot.storage.market_repo import MarketRepository

M5 = Timeframe.M5
_STEP = M5.duration
Prices = tuple[Decimal, Decimal, Decimal, Decimal, Decimal]  # open, high, low, close, volume
_BLOCK = timedelta(days=4)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_KEPT = 64


def _common_step(values: list[Decimal]) -> Decimal:
    """The largest step of which every value is a multiple."""
    places = max(max(0, -int(v.normalize().as_tuple().exponent)) for v in values)
    whole = [int(v.scaleb(places)) for v in values]
    return Decimal(math.gcd(*whole)).scaleb(-places)


class Tape:
    """Bars of all coins, read in blocks when they are needed."""

    def __init__(self, repo: MarketRepository, cfg: AppConfig, end: datetime) -> None:
        self._repo, self._cfg, self.end = repo, cfg, end
        self._blocks: OrderedDict[tuple[str, int], dict[datetime, Prices]] = OrderedDict()
        self._instruments: dict[tuple[str, int], Instrument | None] = {}
        self._slow: dict[tuple[str, Timeframe], Bars] = {}
        self._funding: dict[str, dict[datetime, Decimal]] = {}

    # ---------------------------------------------------------------- bars
    def bar(self, symbol: str, t: datetime) -> Prices | None:
        """The 5M bar that opens at ``t``, if it is stored and closes by the end."""
        if t + _STEP > self.end:
            return None
        n = (t - _EPOCH) // _BLOCK
        key = (symbol, n)
        block = self._blocks.get(key)
        if block is None:
            a = _EPOCH + n * _BLOCK
            block = self._repo.prices(symbol, M5, a, a + _BLOCK)
            self._blocks[key] = block
            if len(self._blocks) > _KEPT:
                self._blocks.popitem(last=False)
        else:
            self._blocks.move_to_end(key)
        return block.get(t)

    def step(self, symbol: str, t: datetime, notional: Decimal) -> MarketStep | None:
        c = self.bar(symbol, t)
        if c is None:
            return None
        return MarketStep(
            symbol=symbol,
            start=t,
            end=t + _STEP,
            open=c[0],
            high=c[1],
            low=c[2],
            close=c[3],
            volume=c[4],
            slippage_bps=self.slippage_bps(symbol, t, notional),
        )

    def slippage_bps(self, symbol: str, t: datetime, notional: Decimal) -> Decimal | None:
        """Half the assumed spread plus market impact: recent range x sqrt(size / volume)."""
        b = self._cfg.backtest
        traded = spans = 0.0
        known = 0
        for k in range(1, b.impact_bars + 1):
            c = self.bar(symbol, t - k * _STEP)
            if c is not None:
                high, low, close, volume = (float(x) for x in c[1:])
                traded += volume * close
                spans += (high - low) / close
                known += 1
        if traded <= 0:
            return None  # the configured slippage remains
        share = float(notional) / (traded / known)
        impact = float(b.impact_coefficient) * spans / known * math.sqrt(share) * 1e4
        return Decimal(str(round(float(b.spread_bps) / 2 + impact, 6)))

    # ------------------------------------------------------------ contracts
    def instrument(self, symbol: str, t: datetime) -> Instrument | None:
        """Contract steps read from the candles of the days before ``t``.

        NOT the official specifications (D-029): every price is a multiple of the tick size
        and every volume of the quantity step, so their common step is known from the trades
        themselves. Leverage, minimum value and maximum quantity are assumptions. Only a
        study account accepts this.
        """
        week = (t - _EPOCH) // timedelta(days=7)
        key = (symbol, week)
        if key not in self._instruments:
            until = _EPOCH + timedelta(days=7 * week)
            since = until - timedelta(days=self._cfg.backtest.instrument_days)
            bars = list(self._repo.prices(symbol, M5, since, until).values())
            self._instruments[key] = self._read_steps(symbol, bars, until)
        return self._instruments[key]

    def _read_steps(self, symbol: str, bars: list[Prices], at: datetime) -> Instrument | None:
        volumes = [c[4] for c in bars if c[4] > 0]
        if len(volumes) < 1000:
            return None  # too few to be sure of the step
        quantity = _common_step(volumes)
        return Instrument(
            symbol=symbol,
            base_coin=symbol.removesuffix("USDT"),
            quote_coin="USDT",
            contract_type="LinearPerpetual",
            status="Trading",
            tick_size=_common_step([p for c in bars for p in c[:4]]),
            qty_step=quantity,
            min_order_qty=quantity,
            max_order_qty=max(volumes),
            min_notional=self._cfg.backtest.min_notional,
            max_leverage=self._cfg.risk.max_leverage,
            funding_interval_minutes=480,
            retrieved_at=at,
        )

    # ------------------------------------------------------ slow information
    def hourly(self, symbol: str) -> Bars | None:
        """All 1H bars; the Risk Engine only uses those closed at its decision."""
        return self.bars(symbol, Timeframe.H1)

    def bars(self, symbol: str, tf: Timeframe) -> Bars | None:
        """All bars of a slow timeframe. The reader must use only those already closed."""
        if (symbol, tf) not in self._slow:
            bars = self._repo.get_candles(symbol, tf, end=self.end)
            if not bars:
                return None
            self._slow[(symbol, tf)] = Bars.from_candles(bars)
        return self._slow[(symbol, tf)]

    def funding(self, symbol: str) -> dict[datetime, Decimal]:
        if symbol not in self._funding:
            self._funding[symbol] = self._repo.funding_rates(symbol)
        return self._funding[symbol]
