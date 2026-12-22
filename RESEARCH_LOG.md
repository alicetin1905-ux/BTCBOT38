# RESEARCH LOG

The search for a strategy that passes validation. Every idea is written down before its result, also the ones
that fail. Strategies, versions and stages: [BACKTEST_SPECIFICATION.md](BACKTEST_SPECIFICATION.md).

## Round 1 — slower strategies (started 2026-12-22)

### Why
Phase 10 rejected two of the four strategies. They hold for hours and pay a large part of the risk in costs, and
their entries have no advantage even before costs. Other settings do not help (none of 22 neighbours makes money). So
this round looks at another kind of idea: decisions on 4H candles, with a wider stop. Costs are then a small part of R.

### Data, separated in time
| Period | Use |
|---|---|
| 2020-04 to 2021-12, monthly export, 8 coins (BTC, ETH, XRP, SOL, LINK, LTC, ADA, BNB; as far as they exist) | Choosing. Never used by any study before |
| 2022-03-15 to 2026-06-24, BTC, ETH, SOL, XRP | The complete validation, **once**, for at most one idea |
| From 2026-06-24 | Closed, until every other stage has passed |

### The four ideas, fixed before any result
Common: decided at the close of a 4H candle, LONG and SHORT mirrored, stop at a multiple of ATR(14) on 4H,
targets and stop moves as configured (1.5 / 2.5 / 3.5 R at 40 / 30 / 30%), one position per coin.

| Id | Idea | Rule | Main setting | Neighbours |
|---|---|---|---|---|
| `channel` | A new extreme of many days continues | Close beyond the highest high (lowest low) of the N candles before, on the right side of EMA 200 | N 60, stop 2.5 ATR | N 40, 90; stop 2, 3 |
| `drift` | Returns of the last weeks predict the next days | The returns over N and N/4 candles become both positive (negative) | N 168 (28 days), stop 2.5 ATR | N 120, 240; stop 2, 3 |
| `dip` | A setback in a long trend is bought | EMA 50 above EMA 200 and close above EMA 200; RSI(14) was below L and closes above it again | L 40, stop 2.5 ATR | L 35, 45; stop 2, 3 |
| `squeeze` | Quiet markets start moves | Bollinger bandwidth in the lowest Q% of 100 candles during the last 6, then a close beyond the 20-candle extreme | Q 20, stop 2.5 ATR | Q 10, 30; stop 2, 3 |

### When an idea may go on
Costs: 0.055% fee, 2 bps slippage and half a basis point of spread per fill, and 0.01% funding per 8 hours, always
paid. All of these, for the choosing period:
1. At least 60 trades with the main setting.
2. The average result after costs is positive with the main setting, and in at least 4 of its 5 settings.
3. It is positive in both halves of the trades, in order of time.
4. It is better than entering at any moment in the same coin and direction (the period was a strong bull market, so a
   profit alone proves little), in at least 4 of 5 settings.
5. LONG and SHORT are reported apart. An idea that earns with LONG only is named as such.

If several pass, the one with the highest average divided by its standard error, taken as the median over its settings,
goes on. **If none passes, none is tested.** No fifth idea is added to this round.

### Result of the choosing period
Quick calculation on the 5M candles, apart from the bot's engine. R after costs, stop 2.5 ATR unless named.

| Idea | Trades | Average R, main setting | Its neighbours | Two halves | Better than any moment | LONG / SHORT | Median t |
|---|---:|---:|---|---|---:|---|---:|
| `channel` | 178 | +0.18 | +0.15, +0.19, +0.09, +0.21 | +0.18, +0.18 | +0.15 | +0.39 / −0.18 | 1.70 |
| **`drift`** | 172 | +0.21 | +0.09, +0.13, +0.33, +0.21 | +0.31, +0.11 | +0.21 | +0.29 / +0.10 | **1.72** |
| `dip` | 116 | +0.31 | +0.27, +0.10, +0.10, +0.32 | +0.11, +0.50 | +0.29 | +0.39 / +0.18 | 1.46 |
| `squeeze` | 204 | +0.13 | +0.17, +0.10, +0.07, +0.17 | +0.23, +0.03 | +0.12 | +0.15 / +0.11 | 1.39 |

All four meet the rules. `drift` has the highest median and goes on; the lead over `channel` is negligible. This is weak
evidence: the coins move together, so 172 trades are far fewer independent ones, and the period was a bull market.

## Round 2 — Chandelier Exit with ZLSMA (idea of the owner, 2026-12-22)

### The idea, fixed before any result
Two public TradingView indicators, rebuilt from their published formulas:
- **Chandelier Exit** (everget), ATR length 18, factor 4, on closes: a line that trails the highest close minus 4 ATR
  (lowest close plus 4 ATR) and changes sides when the price closes through it.
- **ZLSMA** 38: twice the linear regression value minus the regression of that value.

| | Rule |
|---|---|
| Entry | 4H close at which Chandelier turns to LONG (SHORT), with the close above (below) ZLSMA |
| Stop | The Chandelier line at that moment |
| Variant A, the candidate | Targets and stop moves as configured |
| Variant B, for information | No targets: the whole position leaves when Chandelier turns, with the line as trailing stop. It needs other take-profit settings, which only the owner decides |
| Neighbours | ATR length 14, 22; factor 3, 5; ZLSMA 28, 50 |

Data, costs and rules for going on are those of round 1, with "at least 4 of 5 settings" read as "at least 6 of 7".
The timeframe is an assumption, because the owner named none. The choosing period has been used once before, so a pass
here is worth a little less than in round 1.
