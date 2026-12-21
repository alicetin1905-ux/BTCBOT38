"""Exposure, open risk, correlation and stress of everything open and pending."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from btcbot.btc_influence.relative import Correlation, correlation
from btcbot.btc_influence.sync import synced
from btcbot.config.models import AppConfig
from btcbot.contracts.common import Direction
from btcbot.contracts.paper import PortfolioRisk
from btcbot.contracts.trading import AccountSnapshot
from btcbot.quant.series import Bars
from btcbot.risk.sizing import Costs, loss_per_unit, sign

ZERO = Decimal(0)
BTC = "BTCUSDT"


@dataclass(frozen=True, slots=True)
class Exposure:
    """One open position, or a pending entry as if it were filled."""

    symbol: str
    direction: Direction
    quantity: Decimal
    price: Decimal  # last price; for a pending entry the expected one
    stop: Decimal
    margin: Decimal

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price

    def at_risk(self, costs: Costs) -> Decimal:
        """How much equity falls from now if the stop is hit. A locked-in profit also counts."""
        return max(
            ZERO, self.quantity * loss_per_unit(self.direction, self.price, self.stop, costs)
        )


def related(
    a: str, b: str, hourly: Mapping[str, Bars], t: datetime, cfg: AppConfig
) -> Correlation | None:
    """Correlation of 1H returns. None without data; ``rho`` None with too little of it."""
    if a not in hourly or b not in hourly:
        return None
    window = timedelta(hours=cfg.portfolio.correlation_hours)
    return correlation(
        synced(hourly[a], hourly[b], t, window), cfg.portfolio.min_correlation_samples
    )


def loss_budget(account: AccountSnapshot, cfg: AppConfig) -> Decimal:
    """What may still be lost today before the day locks."""
    limit = account.start_of_day_equity * cfg.risk.max_daily_loss_pct / 100
    return max(ZERO, account.equity - account.start_of_day_equity + limit)


def _stress(
    held: Sequence[Exposure], betas: Mapping[str, float | None], move: Decimal
) -> Decimal | None:
    """Loss if BTC jumps and every coin follows by its beta, straight through all stops.

    Isolated margin limits the loss of one position to its margin.
    """
    total = ZERO
    for e in held:
        beta = betas[e.symbol]
        if beta is None:
            return None
        result = sign(e.direction) * e.notional * move * Decimal(str(beta))
        total += max(result, -e.margin)
    return max(ZERO, -total).quantize(Decimal("0.01"))


def assess(
    held: Sequence[Exposure],
    account: AccountSnapshot,
    hourly: Mapping[str, Bars],
    t: datetime,
    cfg: AppConfig,
) -> PortfolioRisk:
    costs = Costs.of(cfg)
    pairs: dict[str, float] = {}
    betas: dict[str, float | None] = {}
    for i, a in enumerate(held):
        r = None if a.symbol == BTC else related(a.symbol, BTC, hourly, t, cfg)
        betas[a.symbol] = 1.0 if a.symbol == BTC else (r.beta if r else None)
        for b in held[i + 1 :]:
            c = related(a.symbol, b.symbol, hourly, t, cfg)
            if c is not None and c.rho is not None:
                pairs[f"{a.symbol} {b.symbol}"] = c.rho
    by = {
        d: sum((e.notional for e in held if e.direction is d), ZERO)
        for d in (Direction.LONG, Direction.SHORT)
    }
    gross = by[Direction.LONG] + by[Direction.SHORT]
    move = cfg.portfolio.stress_btc_move_pct / 100
    return PortfolioRisk(
        as_of=t,
        equity=account.equity,
        long_notional=by[Direction.LONG],
        short_notional=by[Direction.SHORT],
        used_margin=sum((e.margin for e in held), ZERO),
        open_risk=sum((e.at_risk(costs) for e in held), ZERO),
        loss_budget_left=loss_budget(account, cfg),
        largest_share=min(1.0, float(max(e.notional for e in held) / gross)) if gross else 0.0,
        stress_up=_stress(held, betas, move),
        stress_down=_stress(held, betas, -move),
        correlations=pairs,
    )
