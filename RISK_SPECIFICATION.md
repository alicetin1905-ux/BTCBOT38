# RISK SPECIFICATION

Status: the **configuration and its validation are implemented** (Phase 1). The Risk
Engine, Account Engine and portfolio checks are **Planned for Phase 9**. The formulas
below are the specification the Phase 9 code will be tested against.

## 1. Configured limits (config/default.toml, version 1.0.0)

| Parameter | Value | Reference equity |
|---|---|---|
| Starting balance | 2,000 USDT | — |
| Risk per trade (ceiling) | 5% | current equity |
| Max margin per trade | 20% | current equity |
| Max leverage | 5x | — |
| Max new trades per day | 3 | Europe/Brussels calendar day |
| Max simultaneous positions | 2 | — |
| Max daily loss | 15% | start-of-day equity (Brussels) |
| Risk tiers | 5 / 2.5 / 1.25 / 0 (NO TRADE) | normal / elevated / severe / critical |
| Margin mode | isolated (simulated) | — |
| Execution | paper only | — |

These are user-set ceilings. Nothing in the system may raise them. The adaptive layer may
only move **down** the tier ladder. Any change to these values needs an entry in
DECISION_LOG.md and explicit approval from the user.

## 2. Startup validation (implemented, `config/models.py`)

The application refuses to start if any of these fail:
- `execution.mode` must be `"paper"`.
- Tiers must be non-increasing, `normal == risk_per_trade_pct`, and `critical == 0`.
- `max_simultaneous_positions × max_margin_per_trade_pct ≤ 100%` (no margin over-commit).
- `max_simultaneous_positions × risk_per_trade_pct ≤ max_daily_loss_pct`. Two full-risk
  stop-outs must not breach the daily lock by themselves (2 × 5% = 10% ≤ 15%).
- `max_simultaneous_positions ≤ max_new_trades_per_day`.
- TP R-multiples must be strictly ascending, and close fractions must sum to exactly 1.
- Pullback range must satisfy min ≤ reference ≤ max. Committee weights must sum to 1.
  Timeframes must strictly descend. The timezone must exist.
- Unknown keys are rejected, so typos cannot be silently ignored.
- Values are parsed as exact Decimals.

## 3. Important interaction: the margin cap usually binds before the risk %

With 20% maximum margin at 5x leverage, the largest allowed position is:

```
max notional = equity × 20% × 5 = 100% of equity      (2,000 USDT at 2,000 equity)
```

Position notional from the risk budget is `risk budget / stop distance %`. The two limits
give the same size only when the stop distance is **5%**. For tighter stops, the margin cap
limits the size, so the **actual** risk is lower than 5%:

| Stop distance | Notional from 5% risk | Allowed notional | Actual risk (before costs) |
|---:|---:|---:|---:|
| 0.5% | 20,000 | 2,000 | 10 USDT (0.5%) |
| 1.0% | 10,000 | 2,000 | 20 USDT (1.0%) |
| 2.0% | 5,000 | 2,000 | 40 USDT (2.0%) |
| 5.0% | 2,000 | 2,000 | 100 USDT (5.0%) |
| 8.0% | 1,250 | 1,250 | 100 USDT (5.0%) |

In short: **effective risk % ≈ min(5%, stop distance %)** under the current configuration.
Intraday breakout stops are typically 0.5–2%, so typical risk per trade will be about
0.5–2% of equity, not 5%.

This is reported, **not changed**. The user confirmed on 2026-12-21 that this behaviour is
intended (DECISION_LOG D-013). The Risk Engine will respect both limits, as the spec
requires ("the actual permitted position must satisfy risk budget AND maximum margin").
`GET /api/v1/config` exposes the threshold as `derived.min_stop_pct_for_full_risk`.

## 4. Position sizing (Phase 9 specification)

```
E            = current equity (Account Engine)
tier_pct     = risk ceiling for the active tier (5 / 2.5 / 1.25 / 0)
R_unit       = |entry − initial_stop|                       (1R, price units)
stop_pct     = R_unit / entry
cost_pct     = fee_entry + fee_exit_at_stop + slippage_at_stop   (fractions of notional)
risk_budget  = E × tier_pct
notional_r   = risk_budget / (stop_pct + cost_pct)          (costs count against the budget)
notional_m   = E × max_margin_pct × leverage
notional     = min(notional_r, notional_m, available_margin × leverage, exchange max qty × entry)
quantity     = floor_to_step(notional / entry, qty_step)    (always round DOWN)
reject if quantity < min_order_qty or quantity × entry < min_notional
leverage     = min(config max_leverage, instrument max_leverage)
margin       = quantity × entry / leverage
```

Every check result goes into `RiskApproval.checks`. One failure means rejection, with
reasons. The `RiskApproval` contract already enforces: approval ⇒ all checks true,
quantity > 0, margin = notional / leverage, tier ≠ CRITICAL.

## 5. Take-profit and stop management

| Event | Action |
|---|---|
| TP1 at 1.5R | close 40%; stop → breakeven (+ estimated round-trip fees where feasible) |
| TP2 at 2.5R | close 30%; stop → TP1 price |
| TP3 at 3.5R | close remaining 30% |

Stops only ever move in the trade's favour. `PaperPosition` rejects any stop worse than
the initial stop (implemented). The position can never grow after entry: open quantity
≤ initial quantity (implemented). This rules out averaging down and martingale at the
contract level.

## 6. Portfolio rules (Phase 9)

- At most 2 open positions; at most 3 new entries per Brussels day (counted at entry
  fill; cancelled entries do not count).
- Correlation: no second position whose return correlation with an open one is above a
  configured threshold in the same direction (an effective duplicate bet). Uses
  synchronised returns and a minimum sample size.
- Open risk = Σ loss-to-stop of open positions, including costs. It is reported and
  limited.

## 7. Daily loss lock (Phase 9)

```
daily_pnl = equity_now − start_of_day_equity
          (equity includes realised + unrealised PnL, fees, funding and modelled slippage)
lock when daily_pnl ≤ −15% × start_of_day_equity
```

On lock: block new entries, cancel pending paper entries, keep managing open positions,
record the event. It resets at the next Europe/Brussels midnight. `start_of_day_equity` and
lock state are persisted in `daily_risk_state`, keyed by Brussels date, so a restart
**cannot** reset them.

## 8. Isolated margin and liquidation (simulation only)

The simulated liquidation price is an **approximation**. Exact Bybit liquidation needs
their tiered maintenance-margin tables and mark-price mechanics. Phase 9 will document the
formula used. The Risk Engine will reject any trade whose stop is not safely inside the
approximate liquidation price. At 5x isolated (20% initial margin), liquidation is roughly
a 19–20% adverse move, far beyond any structural stop this system will place.

## 9. Event restrictions (implemented in Phase 6; enforced by the Risk Engine in Phase 9)

| Situation | Restriction |
|---|---|
| Major scheduled macro event | New entries blocked from 30 min before until 15 min after (configurable). A date without a time blocks the publisher's whole day |
| Critical unscheduled event, confirmed | NO_TRADE until conditions are stable |
| Critical unscheduled event, reported but not verified | New entries blocked until conditions are stable |
| Rumour or social media only | CAUTION at most |
| Outage of the execution venue (Bybit), confirmed | NO_TRADE; data and execution restricted, until resolved and stable |
| No current calendar covers now and the next block window, or no news source was read recently | New entries blocked (`block_when_events_unknown`) |
| One source is down or stale, the others work | CAUTION, score at least 50 |

*Stable* = at least 60 minutes since the newest evidence, and volatility, spread and depth all
measured normal for 15 minutes without a gap. Missing measurements are not stable.

BLOCK_NEW_ENTRIES also means that a pending entry may not fill. NO_TRADE also cancels
pending entries. Open positions keep their stops and stay managed. An event can never
raise a limit, widen a stop, or choose a direction.
