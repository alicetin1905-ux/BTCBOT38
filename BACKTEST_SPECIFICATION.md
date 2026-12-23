# BACKTEST SPECIFICATION

Status: **implemented in Phase 10.** The first full run is in TEST_REPORT.md: no strategy passed. A
simulation of the past is no promise about the future.

The **signal replay** of Phase 8 (`btcbot.tournament replay`) is something else: it has no account
or limits and is never evidence (D-077).

## Data
| Input | Source | Use |
|---|---|---|
| 5M candles, 2022-01 to 2025-01 | Monthly export of `public.bybit.com` (`bybit.monthly`) | Its months 2023-12 to 2024-03 are incomplete. The last candle of a file can be unfinished and is left out |
| 5M candles, 2023-12 to 2024-03 and from 2025-01-31 | Daily trade files of `public.bybit.com` (`bybit.archive`) | Goes first where both exist (D-094) |
| 15M, 30M, 1H, 4H | Made from the 5M candles | Only from complete windows |
| Funding | REST only, `btcbot.data backfill-funding` | Unknown rates are counted per trade, never estimated (D-101) |
| Order book, trade flow | Not in history | Those checks are off, and every signal says so. Never rebuilt from candles |
| News and events | Not in history | As above. Calendars loaded today are not used either: nobody recorded when they were known |
| Contract specifications | Not published for the past | Steps read from earlier candles (D-100) |

At least 365 days are needed; less is reported as a limitation. `python -m btcbot.backtest audit`
shows period, gaps and sources per coin.

## Engine
1. **Signals.** Every strategy is evaluated at every 5M close, with only candles closed by then and
   60 days of history before the first decision. A signal cannot depend on the account, so this is
   done once. It goes through the live strategies, regime and BTC influence code.
2. **Accounts.** In order of time: first the signals of the bars that have just closed, then the next
   five minutes. `propose`, the Risk Engine and the paper engine are the ones of live paper trading.
   Each strategy trades alone on its own account of 2,000 USDT, and once more all together.

What is left out is named in every result: AI committee (D-096), order book, events.

## Execution
| Subject | Rule |
|---|---|
| Entry | At the open after the signal, with slippage. Missed if the price ran away (D-078) |
| Stop and target in one bar | Stop first (`STOP_FIRST`, the only accepted value) |
| Gap beyond the stop | Filled at the open |
| Target | Must be traded through; filled at its own price |
| Moving stop | For a strategy without targets: its line, from the close of the candle that gives it, only towards the price. A line already passed is filled at the next open |
| Limit entry | Must be traded through; expires otherwise. Studied as a separate scenario |
| Fees | Taker fee on every market fill and on targets |
| Slippage | The larger of 2 bps and half the assumed spread plus market impact from earlier bars (D-099) |
| Funding | At the real moments; unknown moments counted |
| Quantity | Rounded down to the contract step, limited by volume |
| Missing candles | Nothing happens in them; the trade is marked |

Net result = change of the account. Gross result = net + fees + slippage + funding. A position that is
still open at the end is valued at the last price, reported apart and not counted as a trade.

## Validation
The limits are in `[validation]`. They were fixed and committed before the first real run (D-097).

| Stage | Passes when |
|---|---|
| SAMPLE_SIZE | At least 100 closed trades. With fewer, every stage is INCONCLUSIVE |
| BACKTEST | Average result per trade positive with a positive lower 95% bound; net profit; profit factor above 1; drawdown at most 30% |
| WALK_FORWARD | The same for the test windows together; standard parameters positive there too; at least 55% of the windows positive; probability of overfitting below 50%; at least 70% of the neighbouring parameter sets positive |
| COST_SENSITIVITY | Average positive with costs ×1.5 and with adverse funding. ×2 is reported |
| MONTE_CARLO | Drawdown at most 40% in 19 of 20 histories; at most 1% chance of losing half; at most 5% chance of a loss |
| REGIME_ANALYSIS | At least 2 regimes with 30 trades and a positive average, and no regime that clearly loses |
| OUT_OF_SAMPLE | In the final test period: at least 30 trades, positive average, drawdown at most 30% |
| PAPER_TRADING | Later, with live data |

- **Walk-forward:** 90 days training, 30 validation, 30 test, moving 30 days at a time. The best set in
  training is used only if it also beats the standard set in validation. Only trades that had closed
  by the end of a window count for the choice.
- **Neighbours:** sets with one changed parameter each, fixed in code (D-103). A setting that changes nothing for a
  strategy is left out, because it would count as proof of stability.
- **Overfitting:** probability of backtest overfitting (all ways to split 10 periods in two), and the
  Sharpe ratio corrected for the number of attempts.
- **Monte Carlo:** 5,000 histories of whole weeks drawn with replacement, with costs up to twice as high.
- **Final test period:** the last 180 days (D-098).
- **Leakage:** `python -m btcbot.backtest leakage` calculates decisions and trades again without the
  later candles. Nothing may change.
- Profit factor 1.3 is a research target only. The win rate is reported and never a criterion.

A PASS or FAIL becomes evidence for exactly that version and those parameters with `record`. One FAIL
rejects the version. Only a person can approve one that passed everything (D-080).

## Experiments (Phase 11)
A changed version goes through the same study as the original, with `python -m btcbot.challenger test`:
- The hypothesis is stored first, and the attempt before it runs. A stopped attempt counts.
- The original version was the first look at this history. Attempt *n* needs a confidence of
  100 − 5 / *n* percent (97.5 for the second, 99.5 for the tenth) in every interval. After ten: new data.
- Same period, coins, costs and limits as the run of the active version. Only parameters of that strategy can
  differ, or coins can be left out. The final test period stays closed until every other stage passes.
- The verdicts go to the strategy register under a new version. Nothing becomes active.

## Output
Per run: an HTML report, the trade journal and the equity curve as CSV, and the same data in the
database. Figures: starting and ending balance, net and gross result, return, profit factor, win rate,
average win and loss, expectancy, average R with its interval, drawdown, Sharpe, Sortino, Calmar,
number of trades, fees, funding, slippage, and results per direction, coin, regime and month.
