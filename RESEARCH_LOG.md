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

### Result of the choosing period
PF is the profit factor after costs, in R. "Without 5" leaves out the five best trades.

| Strategy (main setting) | A: trades | A: PF | A: average R | B: trades | B: PF | B: average R | B: without 5 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `turtle` 20/10 | 38 | 1.02 | +0.01 | 52 | 3.11 | +0.80 | −0.27 |
| `ema` 12/50 | 18 | 1.05 | +0.02 | 36 | 6.90 | +1.33 | 0.00 |
| `midline` 30 | 36 | 1.19 | +0.09 | 57 | 2.46 | +0.43 | −0.13 |
| **`superflip` 3** | 540 | 1.26 | +0.15 | 746 | 1.39 | +0.18 | +0.10 |
| `average` 20 | 26 | 0.50 | −0.32 | 225 | 1.54 | +0.08 | −0.02 |

For comparison, the main settings of the earlier rounds: `channel` 1.34, `drift` 1.39, `dip` 1.60, `squeeze` 1.24, Chandelier with
ZLSMA 0.88 (A) and 1.67 (B).

- **The high profit factors are a few lucky trades.** Without their five best trades the daily strategies earn nothing.
  They also have fewer than 60 trades, so by the rules above there is no conclusion, except for `average`.
- `average`: variant A has 26 trades, no conclusion. Variant B is positive in all three settings, but not without its five
  best trades.
- **`superflip` variant A meets every rule and goes on**: 540 trades; factor 2, 3 and 4 give +0.02, +0.15 and +0.09 R; halves
  +0.12 and +0.17; LONG +0.21, SHORT +0.06; better than any moment in all settings (+0.17 with factor 3). Its 95% interval
  by week is 0.00 to +0.30 R. Factor 2 earns almost nothing, so it is sensitive to that setting.
- Variant B of `superflip` earns a little more, but needs other take-profit settings (the owner's decision).

## From quick calculation to the bot (rules fixed before any result, 2026-12-22)
`drift` (round 1) and `superflip` (round 3) are now strategies of the bot, version 1.0.0, not approved. The bot adds what the quick
calculation leaves out: 5M confirmation, BTC influence, no trade against a 4H trend regime, at most two positions and
three trades a day, and its own sizes. The refusal without room to the next 1H or 30M level is off for both: such
levels lie within their stop distance.

1. **First again on 2020-2021, with the real Risk Engine and paper engine.** Only a strategy that is still positive after
   costs there goes on. No setting is changed because of this run.
2. **Then once on 2022-03-15 to 2026-06-24**, BTC, ETH, SOL and XRP, with every stage and limit of `[validation]` as it was
   fixed in Phase 10.
3. That period has now been looked at by five versions, and these are the sixth and the seventh. The verdict uses the
   95% interval of the existing rules, as each is the first version of its strategy. The stricter interval for seven looks
   (99.3%) is reported next to it.
4. A failure is final for that version (D-097).

### Step 1: 2020-2021 with the real engine
From 2020-06, eight coins, one account per setting, start balance 2,000 USDT.

| Strategy | Trades | Average R | Its eight neighbours | LONG / SHORT | Largest drawdown | Goes on |
|---|---:|---:|---|---|---:|---|
| `drift` | 84 | +0.11 | all positive, +0.09 to +0.29 | +0.20 / −0.05 | 25% | **Yes** |
| `superflip` | 215 | −0.10 | five negative, three positive (−0.16 to +0.10) | −0.09 / −0.12 | 61% | **No** |

**Why `superflip` differs from the quick calculation.** Not by a mistake: for the same 215 trades both give −0.10 R (correlation
0.99). The bot finds 544 setups, which would earn +0.06 R each, but with at most two positions it can take 215, and those
happened to be the worse ones (−0.09 against +0.16 R for the refused ones). The entries refused by regime, BTC influence
and 5M confirmation were better than average as well (+0.29 R, 133 entries). An advantage that depends on which
of its trades are taken is too weak to trade. Factor 2 is positive here (+0.10 R), but it was the weakest in the quick
calculation; choosing it now would be picking the lucky one. `superflip 1.0.0` stops here and is not tested on 2022-2026.

### Step 2: the complete validation of `drift` (run `bt-5b55d4a9bfd1599a76a7`)
2022-03-15 to 2026-06-24, BTC, ETH, SOL, XRP, once.

| | |
|---|---|
| Trades | 285 |
| Average after costs | +0.076 R (95% interval −0.078 to +0.229; at 99.3% wider still) |
| Profit factor | 1.08 |
| LONG / SHORT | +0.076 / +0.075 R |
| By year | 2022 +0.10, 2023 +0.14, 2024 +0.04, 2025 +0.10, 2026 −0.13 R |
| Largest drawdown | 48% |

| Stage | Verdict |
|---|---|
| Sample size | PASS |
| Backtest | **FAIL**: the average may be chance; drawdown 48% exceeds 30% |
| Walk-forward | **FAIL**: 54% of the test windows positive; probability of overfitting 83% |
| Costs x1.5 | PASS: +0.061 R |
| Monte Carlo | **FAIL**: 30% chance of losing half the account, 40% of ending with a loss |
| Regimes | PASS |
| Final test period | Stays closed |

**`drift 1.0.0` is REJECTED.** It did better than the four strategies of Phase 10, but the advantage is too small to tell from chance,
and with 5% risk per trade the drawdowns are far too deep. By the rules above this is final for this version.

## Chandelier Exit with its own exit (decision of the owner, 2026-12-22)
The owner chose to test variant B of round 2: for this strategy only, the Chandelier line replaces the three take-profit steps.
Risk per trade, tiers, margin, leverage, number of trades and the daily loss limit stay as they are, and the line can only move
towards the price, so a stop is never widened. The four existing strategies keep their targets.

Variant B meets the rules of round 2: 192 trades, positive in six of seven settings and in both halves, better than the rise of the
coins. Its steps, fixed before any result:
1. **2020-2021 with the bot's own signals and limits, exit calculated apart from the engine:** 4H regime, BTC influence and 5M confirmation, one
   position per coin, two in total, three a day, no two positions with a correlation above 0.70 in the same direction. It goes
   on only if the average after costs is positive with the main setting and in at least four of its six neighbours. This is
   done before the exit is built into the engine, because `superflip` failed exactly here.
2. The exit in the paper engine, with tests, and step 1 again with the real engine.
3. Once on 2022-03-15 to 2026-06-24, all stages, as for `drift`.

## Round 4 — strategies of the TradingView community (asked by the owner, 2026-12-22)

### The strategies, fixed before any result
Six open-source scripts with rules that can be rebuilt, on 4H candles. Where a page states no value, the usual default of
the indicator is used (marked *). LONG and SHORT mirrored unless named.

| Id | Script | Entry | Stop | Own exit | Neighbours |
|---|---|---|---|---|---|
| `utbot` | [UT Bot, TradeIQ](https://www.tradingview.com/script/pWT8wmAC-UT-Bot-Strategy-with-Risk-Management-TradeIQ/) | Close crosses the UT line (3 × ATR 10), volume at least 1.2 × its average of 20 | 2 ATR | Opposite cross | key 2, 4 |
| `lazybear` | [Squeeze Momentum, LazyBear + PineIndicators](https://www.tradingview.com/script/G40dtEbK-Squeeze-Momentum-Indicator-Strategy-LazyBear-PineIndicators/) | Squeeze (20 / 1.5*) ends, momentum positive and rising, close above EMA 100 and above the last close | 2.5 ATR* | Momentum falls | length 15, 25 |
| `ichimoku` | [Ichimoku + RSI, exlux](https://in.tradingview.com/script/UorXzio2-Ichimoku-RSI-Crypto-trending-strategy/) | Lines 9/26/52* cross, price above all lines, RSI 14* above 50 | 2.5 ATR* | Opposite signal | 7/22/44, 12/30/60 |
| `alligator` | [Momentum Alligator, Skyrexio](https://www.tradingview.com/script/u31hDmOU-Momentum-Alligator-4h-Bitcoin-Strategy/), claims 1.71 | LONG only: Stochastic RSI* crosses up, Awesome Oscillator rising and above its average of 5, price above the daily Alligator*; two signals skipped after a win | 2% | Close below the 4H jaw line | stop 1.5%, 3% |
| `cryptopack` | [Full CRYPTO pack, SoftKill21](https://in.tradingview.com/script/DbRYTl6G-Full-CRYPTO-pack-macd-rsi-obv-ema-strategy/) | Rising candle above EMA 50*, MACD* positive, RSI below 70*, volume above its average of 20* | 2.5 ATR* | Opposite signal* | EMA 20, 100 |
| `rangefilter` | [Range Filter, Forexbros22](https://www.tradingview.com/script/wfySsp6T-Range-Filter-Buy-and-Sell-5min/) | Close above a rising filter (100 / 3*), RSI above 50, ADX 14* above 25 | 1 ATR | 3 R, or ADX below 25 | factor 2, 4 |

- An entry is the first candle at which all its conditions hold. Heikin Ashi candles are not used: their prices never traded.
  The page of `lazybear` also asks for momentum at a low of 100 candles; that contradicts positive and rising, and is left out.
- **Variant A:** the bot's own targets and stop moves with the stop above. **Variant B:** the published exit.
- Costs, data and rules as in round 3, with two more, learned from the earlier rounds: still positive **without the five best
  trades**, and still positive with **at most two positions at once** over all coins, first come first served.
- This is the fourth look at the same period, with 16 ideas in total. One of them passing by luck is likely, so a pass only
  earns the next test.
- Only a passing variant A goes on by itself. A passing variant B needs another exit, which the owner decides for each strategy.

Left out: scripts without visible code or with averaging down, grids or DCA; "7Years Backtest" (profit factor 8.0 from 24 trades,
code hidden); Bitcoin Momentum Strategy (daily, LONG only, too few trades in this period to judge); scripts whose rules
are not stated.

### Result of the choosing period
R after costs, main settings. "Two at once" is the average with at most two positions over all coins.

| Strategy | A: trades | A: PF | A: average R | A: two halves | A: two at once | B: trades | B: PF | B: average R | B: two halves | B: without 5 |
|---|---:|---:|---:|---|---:|---:|---:|---:|---|---:|
| `utbot` | 164 | 1.34 | +0.19 | +0.02, +0.36 | −0.08 | 189 | 1.12 | +0.08 | +0.24, −0.08 | −0.24 |
| `lazybear` | 144 | 1.15 | +0.09 | −0.04, +0.21 | −0.03 | 273 | 0.85 | −0.04 | −0.09, +0.01 | −0.11 |
| `ichimoku` | 133 | 1.11 | +0.06 | +0.15, −0.02 | +0.20 | 122 | 1.36 | +0.24 | +0.52, −0.05 | −0.25 |
| `alligator` | 112 | 0.85 | −0.10 | +0.04, −0.24 | −0.06 | 132 | 0.60 | −0.36 | −0.02, −0.71 | −0.73 |
| `cryptopack` | 196 | 1.33 | +0.18 | +0.36, −0.01 | +0.29 | 289 | 1.51 | +0.26 | +0.63, −0.10 | −0.05 |
| `rangefilter` | 575 | 0.79 | −0.14 | −0.04, −0.23 | −0.10 | 553 | 0.77 | −0.16 | −0.14, −0.19 | −0.19 |

**None goes on.** `cryptopack` is the nearest: positive in all three settings, but its second half earns nothing, and
SHORT loses. `utbot` loses with key 2 and with two positions at once. `lazybear` loses with length 15 and 25, `alligator` and
`rangefilter` lose outright. The claimed profit factor of `alligator` (1.71) is not repeated here: 0.60 with its own exit, in
another period, on more coins and on perpetuals.

## Chandelier Exit with its own exit: step 1 (2020-06 to 2021-12)
Signals of the bot itself, exit calculated apart. Allowed stop at most 14.4% of the price, because it must stay clear of liquidation.

| Setting | Trades | PF | Average R | LONG / SHORT | Without 5 |
|---|---:|---:|---:|---|---:|
| Main (18 / 4 / 38) | 70 | 2.13 | +0.38 | +0.91 / −0.07 | −0.13 |
| ATR length 14, 22 | 66, 73 | 2.65, 1.63 | +0.45, +0.25 | | −0.05, −0.20 |
| Factor 3, 5 | 132, 38 | 1.23, 1.94 | +0.10, +0.37 | | −0.14, −0.32 |
| ZLSMA 28, 50 | 67, 72 | 1.49, 1.87 | +0.20, +0.32 | | −0.26, −0.18 |

All 191 setups without account limits: +0.29 R, PF 1.88. **It goes on:** positive with the main setting and in all six
neighbours. The weak points are plain: SHORT earns nothing, and without its five best trades it loses (−0.13 R). The
95% interval by week is −0.02 to +0.86 R. The bot refuses 52 setups because the line is too far away.

### Step 2: the real engine (2020-06 to 2021-12)
| Setting | Trades | Average R | LONG / SHORT | Largest drawdown |
|---|---:|---:|---|---:|
| Main (18 / 4 / 38) | 68 | +0.40 (PF 2.20; without 5: −0.13) | +0.94 / −0.08 | 26% |
| ATR length 14, 22 | 64, 71 | +0.48, +0.26 | | 26%, 37% |
| Factor 3, 5 | 130, 37 | +0.10, +0.41 | | 45%, 26% |
| ZLSMA 28, 50 | 65, 70 | +0.22, +0.34 | | 36%, 27% |

The engine confirms the calculation apart (70 trades, +0.38 R). Positive with all settings, so **it goes on** to step 3. The shared setting
`stop_buffer_atr` gave exactly the same trades: the stop is the line itself. It is left out of the neighbours before step 3,
because a setting that changes nothing would count as proof of stability.

### Step 3: the complete validation (run `bt-dac90d7e2cbde13da077`)
2022-03-15 to 2026-06-24, BTC, ETH, SOL, XRP, once.

| | |
|---|---|
| Trades | 286 |
| Average after costs | +0.161 R (95% interval −0.145 to +0.609) |
| **Without the one best trade** | **0.00 R**: a single XRP trade earned 47.2 R |
| Profit factor | 1.06 in USDT, 1.37 in R |
| LONG / SHORT | +0.36 / −0.03 R |
| By year | 2022 −0.03, 2023 +0.15, 2024 +0.46, 2025 +0.04, 2026 −0.02 R |
| Largest drawdown | 64% |

| Stage | Verdict |
|---|---|
| Sample size | PASS |
| Backtest | **FAIL**: the average may be chance; drawdown 64% exceeds 30% |
| Walk-forward | **FAIL**: 48% of the test windows positive |
| Costs x1.5 | PASS: +0.149 R |
| Monte Carlo | **FAIL**: 57% chance of losing half the account, 63% of ending with a loss |
| Regimes | PASS |
| Final test period | Stays closed |

**`chandelier 1.0.0` is REJECTED.** Final for this version.

## Round 5 — other kinds of ideas (asked by the owner, 2026-12-22)

### The ideas, fixed before any result
Nearly every idea so far follows a trend with a line on one coin. These six use something else: the coins compared with each
other, a panic, or the time of day. Entry at the open after the named close, mirrored for SHORT unless named. Times in UTC, ATR(14)
of the candles named. The numbers without a source are my own choice.

| Id | Idea | Entry | Stop | Own exit | Neighbours |
|---|---|---|---|---|---|
| `rotation` | The strongest coin of the last weeks stays strong ([evidence is mixed, and weak after costs](https://acfr.aut.ac.nz/__data/assets/pdf_file/0009/918729/Time_Series_and_Cross_Sectional_Momentum_in_the_Cryptocurrency_Market_with_IA.pdf)) | Monday 00:00, at least three coins with history: LONG the highest return of 14 days, SHORT the lowest | 4 ATR 4H | After seven days | 7, 28 days |
| `ratio` | A coin that ran away from BTC comes back | 4H: the logarithm of coin / BTC was more than 2 deviations from its average of 120 candles and comes back within 2. Position in the coin only | 2.5 ATR 4H | Average reached | 1.5, 2.5 deviations |
| `shock` | After a panic the price bounces | 1H: a fall of more than 3 ATR (of the candle before) in one candle, volume at least 3 × its average of 48 | 2 ATR 1H after it | After 24 hours | 2.5, 4 ATR |
| `follow` | Coins follow BTC late | 1H: BTC moves more than 2 ATR in one candle, the coin less than half of that in its own ATR, in the same direction | 2 ATR 1H | After 8 hours | 1.5, 3 ATR |
| `opening` | The first half hour of Wall Street sets the direction (known from shares) | Monday to Friday, 09:30-10:00 New York time: the first 5M close beyond that range before 15:00. One trade per coin per day | Other side of the range, at least 0.5% | 16:00 New York time | first 15, 60 minutes |
| `night` | [Bitcoin rises between 21:00 and 23:00](https://quantpedia.com/strategies/intraday-seasonality-in-bitcoin) | BTC only, LONG only, every day at 21:00 | 2.5 ATR 4H | 23:00 | 20-22, 22-24 |

- **Variants A and B, costs, data and all rules as in round 4.** "Better than any moment" compares with the same holding time.
- `rotation` can have too few trades: most coins start in 2021. Then there is no conclusion.
- This is the fifth look at the same period, with 22 ideas in total. A pass earns the next test and nothing more.
- Left out: funding rates as a signal (they are not in the stored history of this period), and the first day of the week (studies
  contradict each other). A true pair, LONG one coin and SHORT another as one trade, is something the bot cannot do.

### Result of the choosing period
R after costs, main settings. "Two at once" is the average with at most two positions over all coins.

| Idea | A: trades | A: PF | A: average R | A: neighbours | A: two halves | A: without 5 | A: two at once | B: trades | B: PF | B: average R |
|---|---:|---:|---:|---|---|---:|---:|---:|---:|---:|
| `rotation` | 58 | 1.46 | +0.23 | +0.05, +0.10 | +0.21, +0.25 | +0.03 | +0.37 | 108 | 0.96 | −0.02 |
| `ratio` | 102 | 1.14 | +0.09 | −0.02, +0.36 | +0.01, +0.16 | −0.03 | −0.03 | 121 | 1.22 | +0.12 |
| `shock` | 192 | 0.63 | −0.26 | −0.32, −0.36 | −0.18, −0.34 | −0.33 | −0.24 | 197 | 0.78 | −0.14 |
| **`follow`** | 162 | 1.20 | +0.11 | +0.06, +0.04 | +0.14, +0.08 | +0.04 | +0.17 | 182 | 1.02 | +0.01 |
| `opening` | 1399 | 0.98 | −0.01 | −0.08, +0.06 | −0.05, +0.03 | −0.02 | −0.03 | 1488 | 0.98 | −0.01 |
| `night` | 55 | 1.88 | +0.43 | +0.46, +0.25 | +0.71, +0.16 | +0.24 | +0.43 | 590 | 0.82 | −0.01 |

- **`follow` variant A meets every rule and goes on**, the only one. It is weak: the 95% interval by week is −0.14 to +0.36 R, LONG earns
  +0.20 and SHORT loses 0.25 (33 trades), and the settings 1.5 and 3 earn little. Better than any moment by +0.21.
- `rotation` (58) and `night` (55) have fewer than 60 trades in variant A: no conclusion. `night` with the bot's targets holds
  Bitcoin for ten days on average, LONG only, in a bull market: that is no night effect. The effect itself, two hours, costs more than it earns.
- `ratio` earns with 2.5 deviations (+0.36) and not with 1.5. Choosing 2.5 now would be choosing after the result; it does not go on.
- `shock` loses in every setting: a panic went on more often than it bounced.

### `follow` in the bot (rules fixed before any result)
Version 1.0.0, not approved. As with `drift`, the bot adds 5M confirmation, its regime and BTC checks, and its limits. The stop is 1.75 ATR plus the
common 0.25. Neighbours: Bitcoin 1.5 and 3 ATR, stop 1.25 and 2.25, and the shared confirmation and stop settings.

1. 2020-06 to 2021-12 with the real engine. It goes on if the average is positive with the main setting, positive in at least
   70% of the neighbours, and positive without the five best trades. The last rule is new: the Chandelier Exit failed on it.
2. Then once on 2022-03-15 to 2026-06-24, all stages. That is the eighth look at that period; the interval for eight
   looks (99.4%) is reported next to the verdict.

### Step 1: `follow` in the real engine (2020-06 to 2021-12)
| Setting | Trades | Average R | LONG / SHORT | Largest drawdown |
|---|---:|---:|---|---:|
| Main | 72 | +0.39 (PF 1.87; **without the best five +0.25**) | +0.60 / −0.15 | 17% |
| Bitcoin 1.5, 3 ATR | 119, 27 | +0.22, +0.32 | | 34%, 13% |
| Stop 1.25, 2.25 ATR | 79, 66 | +0.20, +0.33 | | 21%, 23% |
| Stop buffer 0.15, 0.4 | 72, 70 | +0.36, +0.37 | | 20%, 19% |
| Confirmation 0.4, 0.6 | 75, 60 | +0.37, +0.57 | | 22%, 17% |

Both halves are positive (+0.33, +0.46), and so are all eight neighbours. **It goes on** to the complete validation. Known before that run:
- LONG only earns, in a period of mostly rising prices.
- 56 of the 72 trades were in LINK, LTC, ADA and BNB. The validation has ETH, SOL and XRP to trade, as fixed for every idea, so there may be
  fewer than 100 trades. The four other coins after 2021 stay unseen.

### Step 2: the complete validation of `follow` (run `bt-fb3f2b0091156051c1da`)
2022-03-15 to 2026-06-24, once. Trades in ETH, SOL and XRP; Bitcoin is only the leader.

| | |
|---|---|
| Trades | 249 |
| Average after costs | **−0.081 R** (95% interval −0.255 to +0.093) |
| Profit factor | 0.82 in USDT, 0.88 in R |
| LONG / SHORT | −0.155 / +0.091 R: the reverse of 2020-2021 |
| By year | 2022 −0.30, 2023 −0.07, 2024 +0.03, 2025 −0.02, 2026 −0.52 R (6 trades) |
| Largest drawdown | 54% |

Sample size passes. Backtest, walk-forward, costs, Monte Carlo and regimes **fail**, and none of the eight neighbours is positive.
**`follow 1.0.0` is REJECTED.** Final for this version.

## What the search says so far (2026-12-23)
27 ideas on 2020-2021 (round 7 with funding rates included), three complete validations, none passed. The final test period has not been opened.

| Strategy | 2020-2021, real engine | 2022-2026, complete validation |
|---|---:|---:|
| `drift` | +0.11 R | +0.076 R, may be chance |
| `chandelier` | +0.40 R | +0.161 R, 0.00 without one trade |
| `follow` | +0.39 R | −0.081 R |
| `superflip` | −0.10 R | not tested |
| `atlas` | −0.07 R | not tested |

- A good result in the choosing period says little: the best looking idea became a loss.
- 2020-2021 was a bull market with little data for most coins. More ideas on the same two years mostly find more luck.
- The validation period has now been looked at by eight versions. Each further look makes a pass there less convincing.

## Watching along on live prices (rules fixed before any result, 2026-12-22)
The owner asked to follow `drift 1.0.0` and `chandelier 1.0.0` on prices that nobody has seen yet. Both stay **REJECTED**. Nothing is traded, also
not on the paper account: the program writes down what each trade would have earned.

1. A watch starts at the moment the program first runs with it. Only signals after that moment count; nothing is filled in from before.
2. The rules are those of the complete validation: the same signals, costs, contract steps, limits, stop before target, and one separate account of
   2,000 USDT per strategy. Different on purpose: all ten coins may trade, so results come sooner, and are also given per coin.
3. A signal is stored once and never changed. Results are calculated from the stored signals and candles, so a missing candle or funding rate
   that is found later can still change a result. Both are counted.
4. Another version, setting, limit or coin list is another watch, that starts at zero. The old one is kept.
5. **Under 100 closed trades there is no conclusion**, whatever the average is. At the pace of the studies (about 65 trades a year in three coins) that takes
   months, also with ten coins.
6. A watch can never approve a strategy. With 100 trades, a 95% interval by week above zero, and a positive average without the five best trades, it is a
   reason to propose a new version, which then needs the complete validation. A clear loss is a reason to stop watching.
7. Prices that were watched are no longer unseen. The final test period of a later version of these two strategies may not count them as such.

## The AI trial (rules fixed before any result, 2026-12-23)
The owner wants a bot that decides for itself: an AI that reads the candles, writes its own strategies for BULL, BEAR and SIDEWAYS, and trades them. It does
so with paper money on an account apart, **without an approved strategy**. That exception is the owner's and holds here only.

1. The AI reads the candles of all ten coins (one year: 1D and 4H in full or nearly so, 1H for the last weeks) and writes strategies in a fixed language. Code tests them on the
   stored candles of that year, with costs, all limits and the real engine. It may improve them twice, and every seven days it starts afresh.
2. The newest 45 days are kept out of every question of the design. A strategy is used if it has at least 20 trades and a positive average on the other days. The
   result on the 45 days is shown on the dashboard and changes nothing.
3. **A result on stored candles is no evidence here.** The AI may remember those prices, and with three rounds it fits them. Only trades after the start of the trial count.
4. At a signal of its strategies, and every four hours, the AI decides: follow, ignore, or a trade of its own. A second question looks for the mistake and can refuse.
5. Two accounts of 2,000 USDT, both with the limits, costs, stops and targets of the paper account: `AI`, and `RULES`, that takes every signal at the same moments without the AI. `RULES` enters
   at the close of the signal and `AI` some minutes later, after its answer. A moment without a usable answer counts on neither.
6. **Under 100 closed trades there is no conclusion.** From then on the AI adds something only if its average is above zero with a 95% interval by week above zero, stays
   positive without its five best trades, and is better than `RULES`.
7. Nothing in the trial approves a strategy. A strategy of the AI that looks good can be proposed as a normal strategy, which then needs the complete validation.
8. Other limits, costs or coins are another trial, from zero. The old one is kept. A new version of the questions is named in the record of every question.
9. The trial reads candles after 2026-06-24. The final test period was not opened for the other strategies, but it can never serve as unseen for a strategy the AI wrote.

### Second version of the design (asked by the owner; rules fixed before any result, 2026-12-23)
The trial is the same one: accounts, limits, costs, coins and the count of 100 trades go on. Only the way strategies are written changes. It replaces rules 1 and 2:

1. The candles go back to 2020, per coin as far as they exist. The AI reads all weeks, the last days, and a stretch of 4H candles from the middle of every phase of the
   halving cycle. Code tests on every candle, each calendar year on an account of its own.
2. A strategy is used if it has at least 20 trades, a positive average, **and a positive average without its five best trades**. The newest 45 days stay apart as before.
3. The cycle of the owner: rising from 500 days before until 500 days after a halving, falling in between. **Three cycles are no proof.** On the four halvings known the phases began
   on 2020-01-01 or earlier, 2021-09-23, 2022-12-26, 2025-09-02 and 2026-12-04. A strategy that uses it must be better than the same strategy without it.
4. A trend without a strategy is tried again after one day. **Every new try makes a lucky one more likely**, so the number tried is shown next to the strategies. It changes nothing in
   rule 3 above: a result on stored candles is no evidence, only trades after the start of the trial count.
5. Trades of strategies of the first and the second version count in the same account. The record of every decision says which strategies it had.

### Third version of the design: liquidations (asked by the owner; rules fixed before any result, 2026-12-24)
The same trial again; accounts, limits and the count of 100 trades go on.

1. At every decision the AI sees the real liquidations that were heard in the last 1, 4 and 24 hours. They are kept, and cannot be used in a strategy, because there is no history to test it on.
2. Estimated clusters are calculated from hourly open interest with fixed assumptions (D-168) that will not be tuned on a result.
3. A strategy with the estimate needs a condition on candles next to it and must have a better average than the same strategy without it, on the same moments.
4. The estimate is compared with the real liquidations, with the size of the price move taken out. Under 500 hours there is no conclusion. "Says something" is a rank correlation of at least 0.1.

**Looked at while building it:** open interest and candles of Binance for four coins, January 2022 to 23 June 2026 (not Bybit, not in this repository). What the price did in the 24 hours after a
4H candle ran through the largest estimated cluster, against all candles:

| | all candles | up through shorts | down through longs |
|---|---:|---:|---:|
| BTC | +0.05% (51% higher) | +0.54% (57%, 186 candles) | +0.39% (58%, 207) |
| ETH | +0.01% (50%) | +0.11% (51%, 283) | +0.09% (51%, 276) |
| SOL | +0.08% (49%) | +0.45% (51%, 443) | +0.16% (53%, 418) |
| XRP | +0.11% (48%) | +0.98% (47%, 299) | +0.85% (54%, 325) |

Before costs, without a test of chance, and a candle that runs through a cluster is a big candle anyway. **This is no evidence for a strategy**, and nothing was changed because of it.

### The practice account (asked by the owner; rules fixed before any result, 2026-12-30)
In its first week the AI answered NO_TRADE at every look and kept none of its new strategies. The owner wants to see trades. So next to the strict accounts, which do not change:

1. At every fixed look (four hours) the AI must name one trade: the best of all shown coins in both directions. No second reader. The stop is 2 × ATR of 1H, the targets are those of all accounts.
2. The same shared checks and the same Risk Engine: at most 2 positions and 3 new trades a day. A coin that is open there cannot be chosen. A full account is not asked.
3. It has questions, tables and 2,000 USDT of its own. The strict questions hold nothing of it. It counts for no rule above, and it cannot approve anything.
4. **Under 100 closed trades there is no conclusion.** Then the question is only whether its choices are better than chance, below.

**What chance does**, measured before the first real choice: BTC, ETH, SOL and XRP, 15 April to 25 May 2026 (before the final test period), every four hours a coin and a direction by lot, through
the same checks, engine and costs. About 6 of 10 choices pass the checks. In 20 runs of 40 days: 43 trades per run (about one a day), **−0.21 R per trade**, 2,000 became 1,784 USDT on average, and
2 of the 20 runs ended higher. One period of 40 days; another one will differ. News was not checked here.

## Round 6 — the ATLAS score on 2H (asked by the owner, 2026-12-23)
ATLAS is the owner's own dashboard, a tab of the iOSAPP page. Source: repository `ATLAS`, `index.html`, commit `081d6d5`. The copy inside
`iOSAPP` is older, has no 2H and adds the points differently; it is not used.

### The idea, fixed before any result
| Part | Rule |
|---|---|
| Score | From −100 to +100 on closed 2H candles. Four groups: trend 35%, momentum 25%, structure 20%, flow 20%. Reduced by at most 35% when 30M, 1H, 4H and 1D together point the other way |
| Entry | The first closed 2H candle at which the score is +25 or higher (LONG), or −25 or lower (SHORT). These are the limits ATLAS itself uses for "Long" and "Short". A new entry needs a candle outside that zone first, or the other direction |
| Stop | As in the ATLAS trade plan: 1.5 × ATR(14), or its Chandelier line (4 / 2) if that is further away |
| Variant A | The bot's own targets and stop moves |
| Variant B | Out at the first closed candle at which the score has left the zone, or at the stop. ATLAS names targets of 1, 2 and 3 R but no exit, so this exit is my reading of it |
| Neighbours | Limit 35 and 45 (45 is "Strong" in ATLAS) |

- The score is calculated by **the original code of ATLAS**, run on the stored candles with the same number of candles as the page loads (500, daily 400).
- **Left out of the flow group, because their history is not stored for this period:** funding rate, open interest, long/short accounts, order book and
  the last trades. What remains there is OBV and money flow. ATLAS shows the last four for the open coin only, so its tiles do without them as well.
  A score on the screen can therefore differ from the score tested here.
- Costs, data and all rules as in rounds 4 and 5: at least 60 trades, positive with the main setting and both neighbours, in both halves, better than any
  moment, without the five best trades, and with at most two positions at once.
- This is the sixth look at the same period, with 23 ideas in total. A pass earns the next test and nothing more.

### Result of the choosing period
R after costs. "Two at once" is the average with at most two positions over all coins.

| Limit | Variant | Trades | PF | Average R (95% by week) | LONG / SHORT | Two halves | Without 5 | Better than any moment | Two at once |
|---|---|---:|---:|---|---|---|---:|---:|---:|
| **25** | **A** | 636 | 1.14 | **+0.08** (−0.05 to +0.22) | +0.08 / +0.09 | +0.13, +0.04 | +0.07 | +0.14 | +0.03 |
| 35 | A | 672 | 1.10 | +0.06 (−0.08 to +0.21) | +0.08 / +0.03 | +0.13, −0.02 | +0.04 | +0.10 | +0.10 |
| 45 | A | 576 | 1.04 | +0.02 (−0.11 to +0.17) | +0.04 / 0.00 | −0.01, +0.05 | 0.00 | +0.07 | +0.06 |
| 25 | B | 2152 | 0.99 | 0.00 (−0.07 to +0.06) | +0.02 / −0.02 | 0.00, −0.01 | −0.04 | +0.06 | +0.01 |
| 35 | B | 2096 | 0.95 | −0.02 | +0.01 / −0.05 | −0.01, −0.02 | −0.05 | +0.04 | 0.00 |
| 45 | B | 1914 | 0.88 | −0.03 | −0.01 / −0.06 | −0.04, −0.03 | −0.06 | +0.02 | −0.03 |

- **Variant A meets every rule and goes on.** The advantage is small and may be chance: the interval contains zero. In its favour: LONG and SHORT earn
  the same, and it does not lean on a few trades. Against it: a higher score is not better. "Strong" (45) earns less than 25.
- **Variant B does not earn anything.** Leaving when the score leaves the zone means about 2,100 trades of half a day, and the costs take the advantage.

### `atlas` in the bot (rules fixed before any result)
Version 1.0.0, not approved. As with the others, the bot adds 5M confirmation, its regime and BTC checks, and its limits.
- The score is rebuilt in Python and must equal the original code on every candle of a test set. 2H and daily candles are put together from 1H candles.
- **Without the vote of the 1D chart:** it needs 210 daily candles and the bot loads 60 days. ATLAS itself skips a chart with too few candles.
- The stop is exactly that of ATLAS, so the common stop buffer does nothing and is no neighbour. Allowed up to 7 ATR of 1H, as with `chandelier`.
- An entry holds until the next 2H close. Neighbours: limit 35 and 45, stop 1.25 and 2 ATR instead of 1.5, confirmation 0.4 and 0.6.

1. 2020-06 to 2021-12 with the real engine. It goes on if the average is positive with the main setting, positive in at least 70% of the neighbours, and
   positive without the five best trades.
2. Then once on 2022-03-15 to 2026-06-24, all stages. That is the ninth look at that period; the interval for nine looks (99.4%) is reported next to it.

### Step 1: `atlas` in the real engine (2020-06 to 2021-12)
The Python score equals the original code (without the 1D vote) on 382 synthetic and 5,364 stored candles, in score, ATR, stop and reduction. The 1D vote
changes the zone in 40 of 28,312 candles (0.1%), so leaving it out hardly matters.

| Setting | Trades | Average R | LONG / SHORT | Largest drawdown |
|---|---:|---:|---|---:|
| Main | 327 | **−0.07** (PF 0.89 and −0.11 without the best five) | +0.01 / −0.17 | 73% |
| Limit 35, 45 | 308, 303 | +0.03, +0.03 | +0.15 / −0.12, +0.08 / −0.03 | 48%, 62% |
| Stop 1.25, 2 ATR | 331, 265 | −0.05, −0.02 | +0.05 / −0.17, +0.09 / −0.15 | 73%, 60% |
| Confirmation 0.4, 0.6 | 333, 306 | −0.06, −0.06 | +0.01 / −0.13, +0.02 / −0.16 | 66%, 71% |

**It stops here.** The main setting loses, and two of six neighbours are positive where 70% is needed. The period 2022-2026 was not used for it.

Why the quick calculation looked better (looked at afterwards, nothing changed because of it):
- Not an error between the two: for the same 327 trades the quick calculation gives −0.066 R and the engine −0.068 R.
- The quick calculation could hold all eight coins at once. The coins reach the limit together, so with at most two positions the engine takes 327 of
  about 690 trades. With two at once the quick calculation also loses over these months: −0.06 R at the 2H close, −0.01 R after the
  confirmation. The +0.03 R in the table above came from April and May 2020, before the engine starts.
- The confirmation costs a little as well: +0.09 R becomes +0.03 R with all coins at once.
- Limits of 35 and 45 are positive here. Choosing one of them now would be choosing after seeing the answer, and +0.03 R is no evidence either.

## Round 7 — funding rates (chosen by the owner, 2026-12-23)
Every idea so far used prices only. The funding rate says something else: how much one side pays to hold its positions.

### What history exists
| Data | Source | Reach |
|---|---|---|
| Funding rate | Binance USDT perpetuals, [public monthly files](https://data.binance.vision/), each checked against its checksum | All eight coins, from January 2020 (SOL from September 2020), every 8 hours, no gap to the end of 2021 |
| Open interest, long/short accounts | The same site | BTC from September 2020, the others from December 2021. **Too short to choose on 2020-2021, so not used** |
| Bybit's own funding and open interest | REST only | Blocked on the development machine |

**The rates are those of Binance, the prices those of Bybit.** The two are related but not equal. Before a strategy could use Bybit's rate in the bot, the
two have to be compared. The files are used for research here and are not in this repository.

### What others found
- A high price for holding LONG [is followed by crashes more often](https://www.bis.org/publ/work1087.pdf) (BIS working paper 1087). That is about futures with an end date, close to funding.
- Private tests of "extreme funding, so take the other side" contradict each other: [one](https://askrubyai.github.io/blog/posts/2026-02-14-funding-rate-contrarian) finds the reverse for BTC, and later
  [no proof](https://askrubyai.github.io/blog/posts/2026-02-26-funding-walkforward-bootstrap/index.html) either way.

### The ideas, fixed before any result
"Rank" is the share of the last 90 days (270 payments) in which the average rate of the same length was lower; equal values count for half,
because about half of all rates are exactly 0.01%. No signal before 90 days exist. A rate
counts from its own payment on; entry at the open of the 5M candle that starts 5 minutes later, or after the named close if that is later.
ATR(14) of 4H, stop 2.5 ATR, the bot's own targets and stop moves. The numbers are my own choice.

| Id | Idea | Entry | Neighbours |
|---|---|---|---|
| `crowd` | When one side pays an extreme price, the other side wins | The rank of the 3-day average becomes 95% or higher: SHORT. 5% or lower: LONG | 90%, 97.5% |
| `trapped` | The crowd is on one side and the price turns against it | The rank of the 3-day average was 90% or higher at one of the last nine payments, and a 4H candle closes below the lowest low of the 20 before: SHORT. Mirrored (10%, highest high): LONG | 80%, 95% |
| `cooldrift` | A trend goes on when the crowd is not in it yet | The signal of `drift` (28 and 7 days), LONG only if the rank of the 7-day average is 50% or lower, SHORT only if it is 50% or higher | 35%, 65% |
| `carry` | Coins that are cheap to hold do better than expensive ones | Monday 00:00, at least three coins: LONG the lowest 7-day average, SHORT the highest. No trade on a side where two coins are equal | 3, 14 days |

- **Only the bot's own exit.** Another exit was allowed for the Chandelier strategy only, and each extra variant is one more chance of luck.
- Costs as in the rounds before, with 0.01% funding always paid. **The average must also be positive with the real rates**, paid or received: they were
  0.012% to 0.033% on average in this period, so 0.01% is too cheap for LONG. Added after looking at the rates and before any result of a trade.
- Rules as before: at least 60 trades, positive with the main setting and both neighbours, in both halves, better than any moment, without the five
  best trades, and with at most two positions at once. New, after `atlas`: the last one also over the months of the real engine, from June 2020.
- This is the seventh look at the same period, with 27 ideas in total. If several pass, the one with the highest average divided by its standard error goes
  on, as the only one. If none passes, none is tested further.

### Result of the choosing period
R after costs. "Real funding" replaces the fixed 0.01% by the rates of Binance. "Two at once" is from June 2020.

| Idea | Setting | Trades | PF | Average R (95% by week) | LONG / SHORT | Two halves | Without 5 | Better than any moment | Real funding | Two at once |
|---|---|---:|---:|---|---|---|---:|---:|---:|---:|
| `crowd` | **95%** | 83 | 1.06 | +0.04 (−0.29 to +0.34) | +0.10 / −0.02 | −0.05, +0.12 | −0.11 | +0.05 | +0.10 | +0.06 |
| | 90, 97.5% | 108, 63 | 0.80, 1.06 | −0.14, +0.04 | | | −0.26, −0.16 | −0.08, +0.12 | −0.09, +0.10 | −0.17, −0.04 |
| `trapped` | **90%** | 86 | 0.71 | −0.20 (−0.64 to +0.23) | −0.09 / −0.32 | −0.43, +0.03 | −0.36 | −0.17 | −0.18 | −0.14 |
| | 80, 95% | 115, 68 | 0.61, 0.77 | −0.28, −0.15 | | | −0.40, −0.35 | −0.27, −0.13 | −0.26, −0.12 | −0.19, −0.05 |
| `cooldrift` | **50%** | 89 | 1.00 | 0.00 (−0.29 to +0.29) | +0.04 / −0.06 | +0.31, −0.31 | −0.14 | 0.00 | 0.00 | −0.01 |
| | 35, 65% | 65, 107 | 0.93, 1.06 | −0.04, +0.03 | | | −0.24, −0.08 | −0.08, +0.08 | −0.05, +0.04 | −0.06, +0.07 |
| `carry` | **7 days** | 72 | 1.10 | +0.06 (−0.21 to +0.33) | +0.20 / −0.06 | +0.11, +0.01 | −0.11 | +0.12 | +0.09 | +0.16 |
| | 3, 14 days | 73, 78 | 1.40, 0.92 | +0.21, −0.05 | | | +0.06, −0.22 | +0.24, −0.05 | +0.24, −0.02 | +0.12, 0.00 |

**None goes on.** The real engine and the period 2022-2026 were not used.
- `crowd` and `carry` fail without their five best trades and in one neighbour, `crowd` also in its first half. `trapped` loses everywhere.
- `cooldrift` is worse than `drift` without the filter (+0.16 to +0.19 R in the same calculation): the filter throws away good trades.
- `carry` with 3 days meets the figures, but it was named as a neighbour. Taking it now would be choosing after the result.
- Checked: ranks calculated a second way (300 of 300 equal); no signal changes when everything after it is removed (four moments, four ideas);
  without its filter `cooldrift` gives the trades of `drift` in round 1, but for the warm-up and the five minutes.

### Earning the funding itself
Not an idea for this bot, only a look at the size, up to May 2026: what a SHORT would have received, before all costs. Holding the same
coin beside it, so that the price does not matter, needs spot trading, which the bot does not have.

| | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026, 5 months |
|---|---:|---:|---:|---:|---:|---:|---:|
| BTC | 17% | 31% | 4% | 8% | 12% | 5% | 0% |
| ETH | 28% | 38% | 1% | 8% | 13% | 5% | 0% |

It was large and has nearly gone. Building spot trading for it is not worth it now.

**A consequence for the earlier rounds:** they charged 0.01% per 8 hours. In 2020-2021 LONG really paid about two to three times as much, so their LONG results in that
period look better than they were. In 2022-2026 0.01% was about right or too dear, so the validations are not flattered by it.
