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

### Result of the choosing period
R after costs. Settings: ATR length, factor, ZLSMA.

| Setting | A: trades | A: average R | B: trades | B: average R | B: LONG / SHORT |
|---|---:|---:|---:|---:|---|
| **18, 4, 38** | 77 | −0.08 | 192 | +0.23 | +0.50 / −0.02 |
| 14, 4, 38 | 76 | −0.12 | 191 | +0.26 | +0.52 / +0.01 |
| 22, 4, 38 | 87 | −0.09 | 202 | +0.14 | +0.36 / −0.05 |
| 18, 3, 38 | 183 | −0.03 | 361 | −0.01 | +0.12 / −0.13 |
| 18, 5, 38 | 38 | −0.25 | 127 | +0.23 | +0.54 / −0.05 |
| 18, 4, 28 | 77 | −0.14 | 165 | +0.25 | +0.65 / −0.08 |
| 18, 4, 50 | 81 | −0.08 | 203 | +0.17 | +0.45 / −0.06 |

- **Variant A fails**: it loses in all seven settings. With a stop of about 4 ATR the targets are too far away.
- **Variant B looks better**: positive in six of seven settings, and better than the average rise of the coins in the
  same time (+0.25 R). But it earns with LONG only, in a bull market. The 95% interval (by week) of the main setting
  is −0.03 to +0.54 R, and without its five best trades +0.03 R is left. That is no proof.
- B cannot be tested by the bot yet. Its exit replaces the take-profit steps, and that is a decision of the owner.

## Round 3 — five published strategies (asked by the owner, 2026-12-22)

### The strategies, fixed before any result
Rules as published, LONG and SHORT mirrored, decided at the close and entered at the next open.

| Id | Source and claim | Entry | Own exit | Neighbours |
|---|---|---|---|---|
| `turtle` | [altFINS](https://altfins.com/knowledge-base/which-trading-strategy-works-crypto-stocks-forex-backtest), profit factor 1.44 | Daily close above the 20-day high | Close below the 10-day low | 15/7, 30/15 days |
| `ema` | altFINS, profit factor 1.77 | Daily EMA 12 crosses EMA 50 | Crosses back | 10/40, 15/60 |
| `midline` | Zarattini, Pagani, Barbon, "Catching Crypto Trends" ([summary](https://www.cxoadvisory.com/technical-trading/crypto-asset-trend-following-strategies/)), Sharpe above 1.5 for 20 coins | Daily close above the highest close of 30 days | Close below the trailing middle of the 30-day range of closes | 20, 60 days |
| `superflip` | [TradingView](https://www.tradingview.com/script/NgSIfKQx-Bitcoin-SuperFlip-Supertrend-EMA-Trend-Following-Strategy/), no figures | 1H Supertrend turns, on the right side of EMA 200. Its settings are not stated: the usual 10 / 3 is used | Supertrend turns back | factor 2, 4 |
| `average` | [Studies](https://link.springer.com/article/10.1007/s10479-019-03357-1) of moving averages of 5 to 100 days, no profit factor | Daily close crosses the 20-day average | Crosses back | 10, 50 days |

- The sources name no stop. The bot does not trade without one: 3 ATR(14) of the same candles, never widened.
- **Variant A:** the bot's own targets and stop moves. **Variant B:** the published exit, plus that stop.
- Costs, data and rules as in round 1, with "all 3 settings positive". Daily rules trade seldom: **fewer than 60 trades is
  no conclusion**, whatever the figures say.

Left out: the [3Commas RSI strategy](https://cn.tradingview.com/script/eZsaqsZY-BTC-RSI-Strategy-3Commas/), claimed
profit factor 4.03. It buys five more times while the price falls, 1.8 times as much each time, without a stop. That is
averaging down and martingale, which the rules of this project forbid. The oversold and pullback rules of altFINS
lose money in their own test (0.98 and 0.86).
