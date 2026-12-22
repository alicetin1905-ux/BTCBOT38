# RISK SPECIFICATION

Status: **implemented** (Phase 9) in `account`, `risk`, `state` and `execution`, and tested against
these formulas. Everything here is simulation: there are no real orders and no real money.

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
intended (DECISION_LOG D-013). The Risk Engine respects both limits, as the spec
requires ("the actual permitted position must satisfy risk budget AND maximum margin").
`GET /api/v1/config` exposes the threshold as `derived.min_stop_pct_for_full_risk`.

## 4. Position sizing (`risk/sizing.py`, `risk/engine.py`)

```
E            = current equity (Account Engine)
tier_pct     = risk ceiling for the active tier (5 / 2.5 / 1.25 / 0)
R_unit       = |entry − initial_stop|                       (1R, price units)
stop_pct     = R_unit / entry
cost_pct     = fee_entry + fee_exit_at_stop + slippage_at_stop   (fractions of notional)
             + slippage at entry (market orders) + 0.03% reserved for funding
risk_budget  = E × tier_pct
notional_r   = risk_budget / (stop_pct + cost_pct)          (costs count against the budget)
notional_m   = E × max_margin_pct × leverage
notional     = min(notional_r, notional_m, available_margin × leverage, exchange max qty × entry)
quantity     = floor_to_step(notional / entry, qty_step)    (always round DOWN)
also         : loss at the stop ≤ what may still be lost today − open and pending risk
reject if a part of 40 / 30 / 30% < min_order_qty, or quantity × entry < min_notional
leverage     = min(config max_leverage, instrument max_leverage)
margin       = quantity × entry / leverage
```

Fees are counted at the taker rate, also for limit orders. A slippage measured in the order book
counts when it is worse than the configured one.

**At the fill the size is calculated again** with the real price, the equity of that moment and the
other open risk. It can become smaller or zero, never larger than approved. The daily lock and the
position and trade limits are checked again too.

### Tiers
The worst cause counts; causes do not add up. Nothing raises a tier's percentage.

| Tier | Risk | Cause |
|---|---|---|
| ELEVATED | 2.5% | 33% of the daily loss limit used; event risk CAUTION; high or expanding volatility; BTC does not confirm; one objection of the supervisor |
| SEVERE | 1.25% | 66% of the daily loss limit used; event-driven market; BTC shock or high BTC risk; two or more objections of the supervisor |
| CRITICAL | no trade | daily loss limit reached; events block entries; the supervisor says NO_TRADE or REJECT |

The causes and the 33% and 66% are unvalidated starting values (D-086).

### Checks
`fresh` (at most 60 s old), `complete_strategy`, `strategy_approved`, `committee` (a candidate decision
for exactly this coin view, strategy and direction, with a score of at least 75), `supervisor`, `events_allow`,
`btc_allows`, `regime_known`, `day_open`, `daily_trades`, `positions`, `symbol_free`, `new_setup`,
`values_current`, `correlation`, `tier`, `instrument`, `instrument_current` (at most 7 days old),
`price_steps`, `stop_before_liquidation`, `size`, `system_healthy`, `exit_supported`.

All of them run every time. Missing information is a failure. A study account (simulated history) may
waive `complete_strategy`, `strategy_approved`, `committee`, `supervisor`, `events_allow`,
`btc_allows`, `regime_known`, `instrument_current` and `exit_supported`; the approval then names what was waived (D-087).

`supervisor` needs a review of exactly this proposal, made after it and before now, that allows the trade.
With CONDITIONAL_APPROVAL the measured slippage may not be above the limit in the review. The supervisor can
refuse or lower the risk; it cannot raise a tier, a size or a limit, and an approval lifts no other check
(D-107). A review that says no counts in a study account too.

`system_healthy` needs the watchdog's answer of this moment, without a failed or unknown required check. A study
account may waive it, because history has no running system; the paper account never.

`exit_supported` refuses a trade without targets. Such a trade ends only at a stop that the strategy moves, and the
live process cannot move it yet. Only a study account may waive this (D-141).

**Audit.** `python -m btcbot.reporting audit` recalculates the rules of this document from the stored orders, fills
and ledger, without any code of the Risk Engine or the paper engine (D-132).

Every check result goes into `RiskApproval.checks`. One failure means rejection, with
reasons. The `RiskApproval` contract already enforces: approval ⇒ all checks true,
quantity > 0, margin = notional / leverage, tier ≠ CRITICAL.

## 5. Take-profit and stop management

| Event | Action |
|---|---|
| TP1 at 1.5R | close 40%; stop → breakeven (+ estimated round-trip fees where feasible) |
| TP2 at 2.5R | close 30%; stop → TP1 price |
| TP3 at 3.5R | close remaining 30% |

Exception, in studies only and by decision of the owner: `chandelier` has no targets. Its stop follows the Chandelier
line at each 4H close, only towards the price.

Stops only ever move in the trade's favour. `PaperPosition` rejects any stop worse than
the initial stop (implemented). The position can never grow after entry: open quantity
≤ initial quantity (implemented). This rules out averaging down and martingale at the
contract level. Breakeven is the entry plus two taker fees, at most the TP1 price.

There is no trailing stop. A stop fills completely, with slippage; after a gap, at the open.

## 6. Portfolio rules (`risk/portfolio.py`)

- At most 2 open positions; at most 3 new entries per Brussels day (counted at entry
  fill; cancelled entries do not count).
- Correlation: no second position whose return correlation with an open one is above a
  configured threshold (0.70) in the same direction (an effective duplicate bet). Uses 7 days of
  synchronised 1H returns, at least 72. Unknown correlation is a refusal. Opposite directions count
  with the opposite sign.
- Pending entries count as positions, as trades of the day and as open risk.
- Open risk = Σ fall in equity from now if every stop is hit, including costs. Together with the
  losses of the day it can never pass the daily limit, apart from gaps and slippage beyond the model.
- Recorded with every decision: long, short and net exposure, share of the largest position,
  correlations, and a stress test: BTC jumps 10% up or down, every coin follows by its beta, no stop
  works, and a position loses at most its margin. The stress test is information, not a limit.
- **Not implemented: sector correlation.** There is no reliable free source of sectors. The measured
  correlation covers the same danger for coins that really move together.

## 7. Daily loss lock (`account/engine.py`)

```
daily_pnl = equity_now − start_of_day_equity
          (equity includes realised + unrealised PnL, fees, funding and modelled slippage)
lock when daily_pnl ≤ −15% × start_of_day_equity
```

On lock: block new entries, cancel pending paper entries, keep managing open positions,
record the event. It resets at the next Europe/Brussels midnight. `start_of_day_equity` and
lock state are persisted in `daily_risk_state`, keyed by Brussels date, so a restart
**cannot** reset them. The database itself refuses to unlock, lower the trade count or delete a day.

- The lock is checked after every step, so also for losses that are still open. It is as exact as the
  steps: with 5M bars, once per 5 minutes.
- The day starts with the last equity valued before midnight. After a stop that lasted past
  midnight, what was lost in between therefore counts for the new day.

## 8. Isolated margin and liquidation (simulation only)

The simulated liquidation price is an **approximation**. Exact Bybit liquidation needs
their tiered maintenance-margin tables and mark-price mechanics, which are not known here.

```
distance to liquidation = 1 / leverage − maintenance margin (2%, an assumption)   → 18% at 5x
a trade is refused if   stop distance > 80% of that distance                      → 14.4% at 5x
```

- The stop is always nearer than the liquidation price, so liquidation only matters after a gap.
- If a step opens at or beyond the point where the margin is gone (20% at 5x), the position loses
  exactly its margin and no more. A gap that leaves some margin is an ordinary stop at the open.
- Isolated margin: a position can never take money from the rest of the account.
- Not modelled: mark price, tiered margin, liquidation fee, insurance fund, auto-deleveraging, and
  funding taken out of the position's margin.

## 9. Event restrictions (determined in Phase 6, enforced since Phase 9)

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

BLOCK_NEW_ENTRIES also means that a pending entry may not fill, and so does unknown event risk. NO_TRADE also cancels
pending entries. Open positions keep their stops and stay managed. An event can never
raise a limit, widen a stop, or choose a direction.

## 10. Accounting model

```
wallet            = start + realised PnL − fees − funding          = sum of the ledger
unrealised PnL    = Σ (last price − entry) × open quantity, in the direction of the trade
equity            = wallet + unrealised PnL
used margin       = Σ entry × open quantity / leverage + margin reserved for pending entries
available margin  = wallet + min(0, unrealised PnL) − used margin, at least 0
daily PnL         = equity − equity at the start of the Brussels day
```

- An open profit cannot be used for a new position; an open loss lowers what is available at once.
- Slippage is in the fill prices and so in the realised PnL. It is shown, but never booked twice.
- The ledger only grows. Every entry has a unique name, so nothing can be booked twice.
- Amounts are booked to 8 decimals with exact decimal arithmetic.

## 11. Paper execution

| Subject | Rule |
|---|---|
| Market entry | First price after the order plus slippage. Cancelled if that is more than 0.25 R worse, beyond the stop or TP1, or without data for 5 minutes |
| Limit entry | Only if the market trades *through* the price; maker fee. At once and as a taker if the open is already better. Expires after 15 minutes |
| Volume | An entry or target takes at most 10% of the volume of a step |
| Partial entry | What was filled stays, the rest is cancelled. Too small to close in three parts = not filled |
| Partial target | The rest stays open; the state and the stop change only when the target is complete |
| Order of events | Stop before target in the same step. For a limit entry, targets do not count in the step of the entry |
| Funding | Rate × value at that moment, on the size then open. Unknown rates are counted, not estimated |
| Missing data | Counted per position; the next open price decides |
| One setup | Is entered at most once, also when its entry was cancelled |
