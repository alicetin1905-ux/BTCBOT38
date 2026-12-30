# KNOWN LIMITATIONS

Current as of Phase 13 (2026-12-22). Only implemented behaviour is described as working.

## Scope
- Implemented: market data, analysis, regime, BTC influence, microstructure, events, the AI
  committee (tried with the real model on one situation), nine strategies and their tournament, Risk Engine,
  simulated account, paper execution, backtester, memory, supervisor, challenger, dashboard, reports,
  health checks, and the trading loop that takes a candidate to a paper trade.
- No strategy is approved, so the system answers NO TRADE. No profitability is claimed or implied.

## Data access
- **Bybit REST (`api.bybit.com`, `api.bytick.com`) returns HTTP 403 (CloudFront geo-block)
  from the cloud development environment.** The public WebSocket and Bybit's public
  archives work there. REST availability depends on the host's country and must be checked
  wherever the system is deployed. Bybit restricts service in some jurisdictions; it is the
  user's responsibility to confirm access is permitted where they run it.
- Funding-rate and open-interest **history** are REST-only. Where REST is blocked, they are
  unavailable and will not be estimated.
- Historical order books exist only from 2023-01-18 (BTCUSDT archive). Earlier periods
  have no microstructure data.
- **Operating decision (D-028): the system runs on archive + public WS data.** These REST
  functions are **implemented and tested against Bybit's documented formats but not
  verified live**, and are unavailable in operation unless REST is reachable: instrument discovery and metadata
  change detection, REST klines, funding / open-interest / long-short history, and REST gap
  recovery.
- Archive candles match Bybit's klines exactly on the days and symbols checked (D-019). Not
  verified: what Bybit's klines show during exchange halts, maintenance or delisting. In those
  windows the archive path would emit flat zero-volume bars, which Bybit may not.
- On a symbol's first listed day (no earlier trade exists) the leading bars before the first
  trade are skipped, with a GAP event.
- A backfill whose first day has no stored bar before it downloads the previous day's file
  too, only to learn the last price before midnight (one extra 70–90 MB for BTCUSDT).
- Archive backfill costs ≈ 70–90 MB and ≈ 15 s per BTCUSDT day (≈ 30 GB, ≈ 1.5 h per year).

## Live data (Phase 2)
- Order books and public trades are stored only when a recording is requested (Phase 5).
- Gaps caused by a WS outage are **detected** (GAP event on the next confirmed bar) but not
  filled automatically. Filling is manual (`backfill-rest` where REST works, or
  `backfill-archive` once the UTC day is complete). Scheduling belongs to the orchestrator.
- `entries_allowed()` exists on the live service, but nothing consumes it yet: the watchdog
  and risk engine come in later phases.
- Stored bars are never overwritten (D-018). If stored data must be replaced after a verified
  correction, it has to be deleted by hand and re-ingested. There is no purge command.

## Analysis (Phase 3)
- All `[quant]` / `[regime]` parameters are unvalidated starting values (D-033). Nothing in
  Phase 3 says whether any structure has predictive value. That is tested in Phases 8–10.
- The regime has no BTC-influence input (Phase 4). EVENT_DRIVEN is added by the
  event engine (Phase 6), not by the classifier.
- After a data gap, warm-up restarts. With the defaults, EMA 200 needs 200 bars and the
  regime 113 bars before values reappear (D-031).
- Batch only: each call re-analyses the whole series (60 days of 5M ≈ 2.5 s). An
  incremental per-bar engine for the live loop is not built yet.
- Real-data verification covered 60 days of BTCUSDT (2026-10-22 to 2026-12-20) from the
  archive. Other symbols were tested only through synthetic data.
- Indicator values were checked against our own plain-Python references, not against an
  external charting platform.

## BTC influence (Phase 4)
- **BTC dominance and sector strength are not used.** Each assessment lists them as
  unavailable (dominance: D-036). Liquidations and liquidity deterioration exist only live,
  so on historical data the shock rule runs without them. The `btc_influence` CLI works on
  stored candles and does not pass them.
- All weights and thresholds are unvalidated. On 59 days of real data the shock rule fired
  85 separate times (≈ 1.4 per day, active 4.5% of the time). Whether that is too often is
  a question for Phases 8–10.
- The score is not a probability, and nothing consumes it yet.
- A gap in BTC 5M data makes the context unavailable for 292 bars (≈ 24 h); a gap in 4H
  data for 113 bars (≈ 19 days). This is deliberate (fail-closed), but long gaps are costly.
- A negative correlation counts as no coupling, not as an inverse relation.
- One assessment takes about 60 ms on 60 days of data. That is fine live. A backtest of
  years takes most of its time here.

## Microstructure (Phase 5)
- All `[microstructure]` values are unvalidated (D-033). They were checked only for sensible
  *frequency* on about 8 minutes of six symbols in one evening. Whether any of it predicts
  anything is a question for Phases 8–10.
- **Execution figures are estimates**: the visible book at one instant, without latency, fees,
  hidden or RPI orders, or the reaction of others. No real order can confirm them here.
- The update id rule (+1 per message) is measured, not promised by Bybit (D-041).
- Samples are 0.5 s apart. Orders that appear and vanish in between are not seen.
- Cancelled versus traded is inferred from public trades at the same price. Trades against
  hidden or RPI orders can blur it.
- "Suspicious" has one fixed threshold for all symbols, set above the normal BTC rate
  (40–50 per 5 minutes). On quiet symbols (0–4) it will rarely trigger. The raw counts are
  always reported.
- On fine-tick symbols 200 levels cover only a few bps (BTCUSDT ≈ ±6), so walls further away
  are not seen.
- Symbols without a trade for 120 s, or with fewer than 20 trades in 5 minutes, get no state.
- The pullback range uses the fixed percentages. `pullback.volatility_aware` is not applied
  yet; it belongs to the strategies (Phase 8).
- Entry confirmation was run on real order flow, but with **assumed** candle evidence: no
  current candle history is available here (REST is blocked). The full chain needs a longer
  live run.
- The Risk Engine takes a measured slippage as input, but nothing supplies it yet (orchestrator).

## Events (Phase 6)
- **No crypto news and no exchange announcements** (D-048). A hack, delisting or outage is seen
  late, or only through market data. The only crypto-specific source is Bitcoin Core.
- **The 2027 schedule is transcribed by hand** from the OMB document. Without the 2028 schedule
  entries are blocked from late December 2027.
- For 2027 the CPI, PPI and jobs dates rest on one source until the New York Fed fills the
  month. Release times come from other official calendars, FOMC times from standing practice.
- Unscheduled FOMC meetings are seen only when the Fed publishes them.
- Nothing polls continuously yet: `poll` must run at least hourly, or entries are blocked.
- The Risk Engine and paper execution obey the restrictions, but nothing supplies the market
  conditions or calls the release check yet (orchestrator). Until then a critical event would
  stay blocked.
- Classification is keyword-based and **English only**. It misses unusual wording and does not
  understand irony or context.
- Two outlets that use the same hidden source without saying so count as two origins.
- Titles that describe one event in very different words become two stories. That can miss a
  confirmation, but it cannot create one.
- A calendar entry that silently disappears keeps blocking; only an explicit cancellation or
  a new time changes it.
- Free sources for token unlocks were not found.
- Bybit's own announcements are geo-blocked here. A Bybit outage is seen through the
  market data connection (Phase 2), not through news.
- Strategy performance around events is not measured yet; every reaction lists it as
  unavailable.
- All `[events]` values except the 30 / 15-minute windows are unvalidated (D-033).

## AI committee (Phase 7)
- **The real model was tried on one stored situation only** (2026-12-22, owner's computer): three meetings, one
  of them through all four rounds, and one supervisor review. All 26 answers were usable at the first
  attempt. That does not show how often answers fail over weeks, or in a fast market.
- The model mixes up timeframes: in one meeting an agent presented 4H values as 1H. Four other agents noticed
  it in the debate. The evidence check covers citations, not the free text.
- **Use of the subscription is a grey area** (D-070). The consumer terms restrict automated use and
  reliance on advice about derivatives. Anthropic can limit or stop it. The bot then has no
  committee, and so no trades.
- Claude Code adds one line of its own to every question ("You are a Claude agent…"). The rest is
  exactly what is stored. A later version may add more; several settings that prevent it are not
  in its public documentation. Check after an update.
- Claude Code itself asks again when an answer is cut off, up to four requests for one stored
  attempt. Their tokens are counted together.
- Whether Claude reports the used part of the limit on every answer is unknown. Without a report
  the bot only stops at the limit itself.
- **Nothing shows that the committee improves results.** It cannot be backtested either (D-096); only live paper trading can show it. Score and confidence are opinions, not probabilities.
- The evidence check proves that a cited number is in the snapshot, not that the conclusion
  follows from it. Numbers in the free text of an argument are not checked.
- All five agents run on the same model, so they can share the same blind spot. Agreement between
  them is weaker evidence than five independent people.
- A model is not deterministic: the same question can give another answer. Only the calculation
  from recorded answers is repeatable.
- An AI may recognise a past period. Answers on old snapshots are therefore no fair test of
  forecasting skill; a backtest needs data from after the model's training.
- One failed answer after its retry costs the decision. Strict on purpose (D-065); it can make
  trades rare.
- The budget ledger is per database, uses configured prices, and does not see other uses of the
  same subscription or key. Claude Code keeps questions in the cache for an hour, which is dearer
  than the configured price, so the list-price value is slightly too low.
- No strategy is approved, so only research meetings are possible. Nothing
  calls the committee on a schedule yet (orchestrator).
- The Risk Analyst cannot judge portfolio exposure; the Risk Engine does.
- All `[committee.ai]` limits except the monthly maximum are unvalidated starting values (D-033).

## Strategies and tournament (Phase 8)
- **There is evidence that two strategies lose money and none that any makes money** (Phase 10). 60 days of three coins gave 35 trades in
  total, 31 of them from one strategy, all SHORT in one falling market. None gets a rank.
- **Signals are rare**: in those 60 days, breakout 1, momentum 3, sweep 0. The first 19 days are
  warm-up. At this rate 100 trades per strategy need years of data or many more coins.
- No LONG signal has occurred on real candles yet, only in made-up test situations.
- A replay has no order-flow check, no event risk and no committee. Live signals pass more checks,
  so a replay says little about them.
- Approval also needs the stage PAPER_TRADING, which needs weeks of live paper trading.
- Entry is a market order at the next 5M open. Spread beyond the fixed slippage, order size, delay
  and unfilled orders are not modelled.
- Funding rates are missing (REST is blocked). The number of unknown moments is shown; the cost is
  not estimated.
- Coins move together, so trades at the same time are not independent. The real uncertainty is
  larger than the interval shows. With four strategies and several variants, one will look good by
  chance; the interval is not corrected for that.
- A tight stop makes costs heavy: with 0.15% for a round trip, a stop closer than 0.5% is refused.
  Of 7 complete breakout setups in those 60 days, 2 were refused for costs.
- Volume and order flow can only be measured with recordings; the value of the AI committee only
  with committee decisions on strategy signals. Both are reported as not measurable.
- Nothing evaluates the strategies on a schedule yet (orchestrator).

## Risk and paper execution (Phase 9)
- **No paper trade can happen yet.** No strategy is approved. Where Bybit's REST service does not answer,
  contract specifications are unknown too (D-029).
- All tests and the check on real candles use **made-up contract specifications**. Real quantity steps
  and minimum sizes can make a trade smaller, or impossible to close in three parts.
- Fills are a simulation. Queue position, order book depth, delay and Bybit's own order rules are not
  modelled. With 5M bars the order of prices within a bar is unknown; the worse order is assumed.
- The liquidation price is an approximation with an assumed maintenance margin (RISK_SPECIFICATION.md §8).
- The daily loss can end above 15%: after a gap, or because the lock is checked once per step. Stops are
  then still followed; open positions are not closed by the lock.
- A stop always fills completely, however thin the market.
- Funding that is due without a known rate is counted, not charged.
- Sector correlation is not implemented: no reliable free source. Correlation says nothing about a coin
  with less than 72 hours of data; such a coin is refused next to another position.
- Correlation 0.70, the tier causes, the 10% stress move and all `[paper]` values are unvalidated (D-033).
- One account per database. Two processes on it are safe, but the later one is refused and must load again.

## Backtesting (Phase 10)
- **No strategy passed.** Trend and breakout lose after costs over four years; sweep and momentum give too few
  trades to say anything (2 and 33). Until a new version passes everything, the system answers NO TRADE.
- The result is that of the signals alone. The AI committee, the order-flow checks and event risk have no
  history. They can only refuse trades; whether they refuse the right ones is unknown.
- Funding is unknown for every moment (1,057 on the shared account). The unfavourable assumption changes no verdict.
- Spread and market impact are assumptions; so are the largest leverage and the minimum order value of the past.
- Only four coins, all large today. Coins that failed are not in the test, which flatters the results.
- Within a 5M candle the worse order is assumed. Real results could be a little better.
- The last 60 days of the final test period were seen in Phase 8 and 9 for three coins, without changing anything.
- Walk-forward windows overlap in training. Trades on several coins at once are treated as one week, not as
  independent, but dependence between weeks is not modelled.
- Four strategies were tried in Phase 10, and more ideas after Phase 13 (RESEARCH_LOG.md). A new idea tested on the
  same history needs a higher bar each time. The research chooses on 2020-2021 and looks at 2022-2026 once per idea.
- Published strategies were rebuilt from their descriptions. Where a page does not give every setting, the usual
  value is used and named; the result may differ from the author's own script.
- The research on 2020-2021 charged 0.01% funding per 8 hours. LONG really paid two to three times as much then (rates of Binance), so LONG
  results of that period are flattered. Open interest has no history before December 2021, except for BTC.
- The ATLAS score in the bot can differ from the one on the dashboard: no 1D vote, about 360 instead of 499 candles for the vote of
  4H, and candles of the bot's own store. `atlas` was stopped after its first test; the dashboard itself was not judged.
- **A stop that a strategy moves exists in the backtest only.** Before such a strategy could trade on paper, the live
  process has to learn it. Until then the Risk Engine refuses its trades. The signal replay skips it.
- A full study takes about an hour on four cores, most of it for the 42 neighbouring settings.

## Memory, supervisor and challenger (Phase 11)
- The real model has reviewed one trade, an invented one from the tests. It rejected it, rightly: the prices did not
  belong to the market it was shown.
- **The memory holds only simulated history so far**: no committee, events, order book or spread. Such records
  are marked as incomplete decisions. Whether the supervisor or the similar setups improve results is unknown.
- There is no committee score with a result yet, so nothing is calibrated. Confidence stays an opinion.
- Alternatives are followed with one exit plan and the standard costs, without order size. For 1,022 trades of
  the study this came within 0.01 R of the account on average.
- Similar setups often come from the same market moves. The interval by weeks corrects part of that.
- The challenger's rules look at the same history in which an experiment is tested. The stricter confidence
  answers that only in part; the final test period and paper trading are the real proof.
- **Attempts are counted per database, and only through `challenger`.** Someone who edits the configuration and
  runs `backtest run` directly has looked without counting.
- The number of attempts does not start again by itself when new data arrives. That is a decision of a person
  (`challenger.max_attempts`).
- FILTER, ENTRY and NEW_STRATEGY proposals need new code first; they cannot be tested as they are.
- A strategy has no list of its own coins yet. A UNIVERSE version that passes needs that before it may be used:
  otherwise it would trade the coins it was not tested on.
- The challenger uses fixed rules and ideas of people. No AI model invents strategies (D-112).
- All values in `[supervisor]`, `[memory]` and `[challenger]` are unvalidated starting values (D-033).

## Modelling assumptions (flagged)
- Fee defaults (taker 0.055%, maker 0.020%) are assumptions to verify (D-011).
- Pullback range 0.15–0.60% is an unvalidated initial setting (D-012).
- Liquidation is an approximation, not Bybit's exact tiered calculation
  (RISK_SPECIFICATION.md §8).
- Committee scores and confidence are **not probabilities** until calibrated. The calculation exists since Phase 11; the data does not.

- Instrument specifications (tick size, qty step, min/max qty, max leverage) are REST-only
  and unavailable where REST does not answer. The Risk Engine refuses every trade without them. They
  will never be guessed (D-029).

## Risk configuration interaction
- With 20% max margin and 5x max leverage, position size is capped at 100% of equity.
  Actual risk per trade equals the stop distance % whenever the stop is tighter than 5%.
  Typical risk will therefore be well below the 5% ceiling (RISK_SPECIFICATION.md §3).
  The user confirmed this is intended (D-013).

## Trading loop
- It has been tested in an invented market, from raw exchange messages to the report, with a scripted model. On live
  data no candidate has occurred, because no strategy is approved. **No paper trade has been made on live data.**
- The Docker image has no login for the AI committee. With an approved strategy the market process has to run outside
  Docker, or with an API key.
- After an interruption within a 5M bar, the low or high of that bar may be from before it. It can close a position
  at its stop, but never at a target. So a stop can be counted as hit although it was not.
- Without a bar the missed time stays a hole. It is counted in the position, and the stop is judged at the next price.
- Candidates are judged one after the other. If meetings are slow, a second one can be too old and is refused.
- The committee and the supervisor ask the model up to 16 questions for one candidate.
- A fall of BTC during a meeting is noticed from its order book, its liquidations and closed 5M bars. A faster move of
  the coin itself is caught by the price check before the supervisor.
- Funding uses the last rate that the exchange announced before the payment, unless the official rate is stored.
- The daily loss lock stops new trades. A jump past the stops of open positions can lose more than 15% in a day.

## Watching without trades
- Results are hypothetical. Order books, news and calendars are not used, as in the studies; slippage and contract steps are estimates.
- Under 100 closed trades there is no conclusion. That takes months. Ten coins trade here and three did in the validation, so the
  figures are not the same quantity.
- A result can still change when a missing candle or funding rate is found later. What was said cannot.
- Every hour one of the three calculating processes is busy with it for about half a minute.
- With `--symbols` for fewer coins than the settings name, the other coins are missing and the watch runs two days behind.

## History from Bybit
- A few old candles contradict themselves. They stay a hole: after a missing 1H or 4H candle the indicators start again, so for some days there are no signals in a test.

## What it is waiting for (dashboard)
- "As if the candle closed now": the volume of an open candle is not complete, so a condition on volume often becomes true only at the end. "Nothing missing" is therefore no promise of a signal.
- It shows the conditions of a strategy. The checks after it (news, Bitcoin, distance of the stop, risk) are only done at a real signal. Coins that news or a calendar closes are named.
- It says nothing about trades on the AI's own judgement.

## Launcher
- **Installed on a Mac on 2026-12-25; both programs run.** Not seen there yet: a start after a restart, an update by itself, a return to the version before, and an answer of Claude Code
  without a window. The update and the return were tried on Linux with the real programs.
- "Runs well" means that both programs work. A version that runs but calculates something wrong is not noticed; that is what the tests before a merge are for.
- It does not keep the computer awake and does not log in.

## AI trial
- The first real playbook (2026-12-23, one year of candles) kept one of six strategies. **The questions of the second version have not run with the real model yet**, only with answers written by the tests.
- Of the halving cycle there are three examples, all of which the AI may remember, and coins that exist for two years saw one phase and a bit. That it helped a strategy in its test can be chance.
- The AI does not read every candle since 2020: that is far more than one question can hold. It reads weeks, days and chosen stretches. Its strategies are tested on every candle.
- Before the listing of a coin there is nothing, so the first years are tested on few coins, and only on coins that still exist today. That makes old results look better than they were.
- Every day that a trend has no strategy adds tries, and with enough tries one passes by luck.
- An AI cannot be tested honestly on old prices, because it may remember them. The test of its strategies on stored candles only sorts out what cannot work.
- The strategies are chosen after several rounds on the same candles. Expect them to do worse live than in their test.
- The two accounts do not enter at the same moment: `RULES` at the close of the signal, `AI` after its answer. In a fast market that is a difference in price.
- The AI cannot close a trade early or move a stop. It decides on entries only.
- **The estimated liquidations are a guess with a formula.** Real leverages, entries, added margin and closed positions of others are unknown. One hour of open interest shows only the
  difference between what was opened and closed. A real level can lie elsewhere. Whether the estimate agrees with real liquidations is not known yet: that needs some days of listening.
- "Better than without" can be a very small difference, for the estimate as for the halving cycle. In a try-out with a strategy written by a test, +0.194 R against +0.189 R was enough. A filter
  that does nothing useful wins such a comparison about every other time. Only the trades after the start of the trial count.
- Bybit gives no history of liquidations. The real ones begin with the first start of this version, only while the program runs, and no strategy can be tested on them yet.
- The comparison is by coin and by hour; it does not check the price of a cluster. Hours that follow each other are alike, so 500 hours say less than 500 separate events.
- Open interest over years is loaded from the exchange as its documentation describes. That was not tried against the real service, which is blocked on the development machine. If a coin has
  none for the first years, a strategy with the estimate is tested on the later ones only.
- Order book, news and funding rate are in the question, but `RULES` does not use the order book, and neither account is filled from a real one: slippage is an estimate.
- The trial does not look at the health checks. It has its own: complete candles at every moment, known event risk, and an answer in time.
- A design keeps two processor cores and 1.5 GB of memory busy for one to three hours. Decisions go on meanwhile, with two more processes for some seconds.
- **The practice account (D-180) is made to trade, not to earn.** A forced choice is no better than the AI is, and nothing shows yet that it is better than chance. It cannot be compared with the
  strict accounts from the same day: it starts later, has no second reader and always answers.
- The real model has not answered the practice question yet; the tests write its answers.
- It shares the subscription of the owner. When its limit is reached, nothing is decided until it is free again.

## Dashboard and reports
- `latest_views` holds the last state only and is overwritten. No decision is reconstructed from it.
- A live judgement uses the last 60 days of candles, as the backtest does. Older levels are not seen (D-126).
- Without REST the 24-hour price change, long-term candles and repair depend on the public archive, which has a
  day only after it ended. Until then the watchdog reports missing candles and blocks new entries.
- Judging ten coins took 33 seconds after a 5M close on the development machine, and 49 while tests were running.
- A coin without any candle is not repaired automatically: its history is loaded once by hand.
- Drawdown and equity are measured at the end of each day, not within the day.
- Sharpe and Sortino need 30 recorded days. Regimes per trade are only known for remembered trades.
- A final report is not made again when missing data arrive later than 12 hours after its period.
- Pages were checked in Chromium only.

## Operational
- The dashboard has no login. It binds to 127.0.0.1 and refuses other host names. Do not expose it. With `scripts/phone.py on` every device in the owner's Tailscale network can see it.
- The Docker image was built and run on Linux x86-64 only. The committee's Claude login is not in the image; the
  containers do not need it, since nothing in them asks a model.
- The process keeps no backups by itself; OPERATIONS.md has the command.
- Values in `[desk]` and `[watchdog]` are unvalidated starting values (D-033).
