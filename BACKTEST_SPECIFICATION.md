# BACKTEST SPECIFICATION

Status: **Planned (Phase 10).** Only the `BacktestResult` and `StrategyVersion`
contracts and the backtest config section exist today. No backtest has been run, and no
performance claim of any kind is made.

The **signal replay** of Phase 8 (`btcbot.tournament replay`) is not a backtest: it follows entry
signals in R, without account, limits, committee, order flow, events or an out-of-sample period.
Its fill rules (D-078) are the starting point for Phase 10. It is never evidence (D-077).

## Data
| Input | Source | Coverage (measured 2026-12-21) | Notes |
|---|---|---|---|
| OHLCV 5M–4H | Bybit REST klines **or** candles aggregated from `public.bybit.com/trading` daily trade files | trades since 2020-03-25 (BTCUSDT) | Aggregated candles are tagged `bybit.archive`. Before use, they will be checked against REST klines where REST is reachable |
| Order book | `quote-saver.bycsi.com` recorded books | since 2023-01-18 (BTCUSDT) | Used only where recorded. **Never rebuilt from candles** |
| Own recordings | `btcbot.microstructure live --record` | from when recording starts | Replayed through the live code. Unrecorded moments are `DATA_UNAVAILABLE`; a backtest must report how many of its decisions had no microstructure data |
| Funding history | REST only | unavailable from the cloud dev env | If missing, the run is labelled "funding not modelled"; never estimated |
| Open interest | REST only | as above | as above |
| News/events | Phase 6 store | from when collection starts, plus official calendars | No historical news is invented. Assessments use `retrieved_at`, so a calendar loaded today was not "known" last year; Phase 10 must decide how to treat official schedules that were published in advance. Periods without event data are reported as such |

Minimum 365 days, 2–3 years preferred (`backtest.min_history_days` ≥ 365 is enforced in
config).

## Engine
Event-driven and chronological. At each bar close `t`, only data with
`known_at ≤ t` is visible. Contracts already reject structures confirmed after `as_of`.
Phase 3 analysis provides this directly: `Analysis.as_of(t)` is the point-in-time view, and
the truncation test proves it equals an analysis of only the bars closed by `t`.
Order of steps at each `t`: data → indicators → regime → BTC influence → microstructure
(if recorded) → event risk (if recorded) → strategy signals → committee or its recorded /
deterministic stand-in → **the same Risk Engine and paper execution code used live** →
account update → decision record.

## Execution realism
Taker/maker fees from config; spread; slippage (base bps plus depth-based where book data
exists); funding at the real funding timestamps; partial TPs (40/30/30); breakeven and
TP1 stop moves; limit non-fills (fill only if price trades *through* the limit); gaps
(fill at the open beyond the stop); quantity rounded down to qty_step.
**Intrabar ambiguity:** if a bar touches both stop and target, assume **stop first**
(`intrabar_assumption = "STOP_FIRST"`, the only value config accepts) unless 1-minute or
trade data establishes the real order.

## Validation
Walk-forward: 90 days train / 30 validation / 30 out-of-sample, rolling (configurable).
A final holdout period is reserved and never used during development. Also: Monte Carlo
(trade-order resampling and cost perturbation), parameter sensitivity, regime breakdown,
cost sensitivity (×1.5, ×2 costs), leakage tests (truncate the future and assert past
decisions are unchanged), confidence intervals where sample size allows.

Profit factor > 1.3 is a research target only. Acceptance requires positive out-of-sample
net expectancy after costs, an adequate sample, acceptable drawdown, and consistency across
regimes. A high win rate alone is never sufficient.

Each of these ends as a `ValidationRun` for one strategy version and one parameter hash. Only
these can bring a version closer to approval, and only a person can approve it (D-080).

## Outputs
`BacktestResult` per segment, CSV trade journal, equity and drawdown curves, HTML report,
cost breakdown, regime and coin breakdowns. Every run records the config fingerprint,
data snapshot id and code version.
