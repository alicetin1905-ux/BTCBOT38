# CHANGELOG

## [Unreleased]
### Fixed
- One old candle of the exchange that contradicts itself no longer stops the loading of all history. It is left out and named.
- One contract that cannot be read no longer hides the specifications of all other contracts. It is left out, listed
  by `discover`, and never traded. A coin name of one character ("4USDT") can be read now.
- The first repair of missing candles waits until it is known whether REST works. It started too early, so the bars
  just before a start were missing for an hour, and new positions were blocked.
- A message that arrived just before a market scan started could cost the whole scan, without a word in the log.
  The inputs are now taken at the moment of the scan itself. A scan that fails is logged, and tried again if its
  inputs failed.
### Added
- **AI trial, practice account** (D-180): every four hours the AI must choose the best trade of that moment, also in doubt, on an account of its own. The strict accounts do not change. Setting `practice` in `[trial]`, migration 0014 (two tables).
- `scripts/phone.py`: the dashboard on your own phone, through your own Tailscale network. Never on the internet.
- `python -m tests.real_model`: asks the real model every kind of question once, committee and supervisor. It can
  never lead to a trade. The committee has a rehearsal mode for it (`decide(rehearse=True)`).
- Five strategies from the research, none approved: `drift`, `superflip`, `chandelier`, `follow` and `atlas`, the score of the
  owner's dashboard on 2H. Three were
  rejected by the complete validation, `superflip` stopped before it.
- A strategy can have its own exit instead of three targets: a stop that follows its line, only towards the price. In
  studies only; the Risk Engine has a 23rd check, `exit_supported`, that refuses it elsewhere.
- Watching without trades: the market process follows `drift` and `chandelier` on live prices and shows what they would have
  done, on the page "Strategies". Hypothetical, apart from the paper account; both stay rejected. Settings in `[watch]`.
- Migration 0011 (four tables), API section `watching`.
- **AI trial**: an AI writes its own strategies per trend (BULL, BEAR, SIDEWAYS) from a year of candles, improves them on a test by code, and decides on
  its own trades with a second reader. Paper money, on an account apart, next to the same strategies without the AI. Page "AI trial", section `ai-trial`, settings in
  `[trial]`, migration 0012 (five tables).
- **AI trial, second version of the design**: candles since 2020; the halving cycle of the owner as information and as a condition, always tested with and without; tests per
  calendar year; no strategy that earns with five trades only; a trend without a strategy is tried again the next day; the AI sees what it tried before. Written next to the trading,
  so the running trial goes on. Settings `history_from` (was `history_days`) and `retry_days`.
- **AI trial, liquidations**: the real liquidations of Bybit are kept from now on, with the times in which the program listened, and shown to the AI at every decision. Estimated clusters from
  hourly open interest, as information and as four words for strategies, always tested with and without. A comparison of the estimate with the real ones on the page "AI trial". Migration 0013
  (two tables). All strategies are written again once; the running trial goes on.
- **"What it is waiting for"** on the page AI trial: how close each strategy of the AI is to a signal, per coin and per condition, and when the AI looks again.
- **Launcher for a Mac** (`scripts/launcher.py`): starts both programs after login and after a stop, installs a new version from `main` and takes it back if it does not run well.
- A second market process on the same database is refused.
- RESEARCH_LOG.md: every idea with its rules, written before the result, also the ones that failed.
### Changed
- The page "Strategies" says that no result is stored in this database, instead of "not tested yet".
- The room to the next zone is not required for strategies that decide on 4H or 1H candles; it is still reported.
- The health check of the clock no longer reads the whole candle table: 0.5 ms instead of 0.2 s per coin with five million candles.
- BTC influence is calculated about four times faster, with the same results.
- Neighbours that change nothing for a strategy no longer count as proof of stability.
### Documentation
- Loading the first 65 days over REST, where Bybit's REST service answers: minutes instead of many gigabytes.

## [0.13.0] — 2026-12-22 — Phase 13: integration and certification
### Added
- Trading loop: a candidate goes through committee, second look, supervisor, Risk Engine and paper engine to the
  trade memory. Paper only. Every candidate leaves a record, shown on the page "Scanner".
- Open positions are followed on every public trade, also over interruptions and restarts.
- `python -m btcbot.reporting audit`: recalculates the risk rules from what is stored.
- Integration tests of the complete chain, with every fault of the specification.
- CERTIFICATION_REPORT.md.
- Migration 0010 (one table), three settings in `[desk]`, `watchdog.follow_seconds`.
### Changed
- The Risk Engine has a 22nd check, `system_healthy`; the watchdog an 18th, the trading loop.
- An open position without a price for 60 seconds blocks new entries (was 12 minutes).
### Fixed
- The momentum strategy could only signal in a replay, never live (D-131).
- `no_room` failed on a new account.
- Refusals between the committee and the Risk Engine are now in the trade memory (`TRADING_LOOP`).
- Two interruptions shortly after each other could lose prices of an open position.

## [0.12.0] — 2026-12-22 — Phase 12: dashboard, reports and operations
### Added
- `orchestrator`: follows the public streams, stores the last state and one measurement a minute, and judges
  every coin after each 5M close. Reads news and calendars and repairs candles. It does not trade.
- Dashboard (React and TypeScript) with ten screens and live updates, served by the API.
- `GET /api/v1/dashboard`, `/dashboard/{section}`, `/committee/{id}`, `/positions/{id}`, `/reports/{id}` and
  `WS /api/v1/stream`.
- `watchdog`: 17 health checks and the answer whether new entries are allowed.
- `reporting`: daily, weekly and monthly reports in Brussels time, as page and as JSON.
- `python -m btcbot.orchestrator`, `watchdog`, `reporting` and `storage backup`.
- Dockerfile, `compose.yaml`, JSON logs without secrets.
- Migration 0009 (five tables), config `[desk]` and `[watchdog]`.
### Changed
- The API refuses unknown host names and sends a content policy with every page.
- `/health` also says whether there is a database.


## [0.11.0] — 2026-12-22 — Phase 11: memory, supervisor and controlled learning
### Added
- `supervisor`: reviews every proposal between committee and Risk Engine, with rules in code and one question
  to the model. It can refuse a trade, lower its risk or set a slippage limit.
- `memory`: one unchangeable record per decision with everything known at that moment; results and ten
  alternatives added when they become known; similar setups, lessons, calibration, and missed trades.
- `challenger`: finds weaknesses, writes proposals, and tests a proposal as a new version with a counted
  attempt and stricter proof each time.
- `python -m btcbot.memory` and `python -m btcbot.challenger`.
- Migration 0008 (six append-only tables), config `[supervisor]`, `[memory]` and `[challenger]`.
### Changed
- The Risk Engine has a 21st check, `supervisor`, and stores regime, BTC view, events and code version.
- Neighbouring settings of a changed version include the standard value. A study can test one strategy.
- Layers: `memory` 16 and above moved up (D-106).

## [0.10.0] — 2026-12-22 — Phase 10: backtesting and statistical validation
### Added
- `backtest`: every strategy over years of history, through the same Risk Engine and paper engine as live
  paper trading; one account per strategy and one with all four.
- Slippage that grows with the size, dearer costs, limit entries, adverse funding.
- Validation: walk-forward, 42 neighbouring parameter sets, probability of overfitting, Monte Carlo by
  week, market regimes, and a final test period that opens once per version.
- Limits for passing in `[validation]`, committed before the first full run.
- HTML report (one file), CSV journal and equity curve, and `python -m btcbot.backtest`.
- Data: `backfill-monthly`, `backfill-funding`, and `backfill-archive --jobs`.
- Migration 0007 (five append-only tables).
### Changed
- `Candle.turnover` can be unknown. Candles have a fourth source, `bybit.monthly`.
- Layers: `tournament` 14, `backtest` 15 and above moved up by one (D-104).


## [0.9.0] — 2026-12-21 — Phase 9: risk, portfolio, account and paper execution
### Added
- `risk`: position size, 20 recorded checks, tiers that only go down, correlation, open risk, stress
  test and liquidation distance. The size is calculated again at the fill.
- `account`: one accounting model from an append-only ledger, the Brussels trading day and the daily
  loss lock.
- `state`: a condition for every step of a trade, with an audit record.
- `execution`: simulated market and limit entries, partial fills, three targets, stops, breakeven, fees,
  slippage, funding, simulated liquidation, and recovery after a restart or crash.
- `python -m btcbot.execution open|status|history`; `GET /api/v1/account` and `/api/v1/positions`.
- Migration 0006 (eleven tables), contracts in `contracts/paper.py`, config `[portfolio]` and `[paper]`.
### Changed
- `TradeProposal` needs `setup_id`; `RiskApproval` carries its hard limits; `PaperOrder` has a purpose;
  `AccountSnapshot` checks wallet = start + realised PnL − fees − funding.


## [0.8.0] — 2026-12-21 — Phase 8: strategies and tournament
### Added
- `strategies`: common interface, one context per moment, and four strategies: breakout with
  pullback, trend following, liquidity sweep reversal, momentum continuation.
- `quant.pullback`: the pullback definition of §9 with a volatility-aware range.
- `tournament`: replay in R, a separate journal per strategy, leaderboard with a minimum sample,
  ablation, append-only version register, and approval by a person only.
- `python -m btcbot.tournament strategies|signals|replay|leaderboard|journal|approve`.
- `GET /api/v1/tournament` (read-only).
- Migration 0005 (five tables), contracts in `contracts/tournament.py`, config `[strategies]`,
  `[tournament]`, `pullback.min_atr` and `pullback.max_atr`.
### Changed
- `StrategySignal` needs `setup_id`, `risk` and a regime for LONG and SHORT, and names switched-off
  checks in `without`. The committee refuses signals with switched-off checks.
- A strategy candidate in a committee snapshot has `risk` in place of `reward_to_risk`.

## [0.7.1] — 2026-12-21 — Phase 7: the committee uses the user's own Claude subscription
### Added
- Provider `claude-code`: one `claude -p` run per question, without tools, settings, memory, files
  or API keys (D-070, D-071). It is the new default; `anthropic` (API key) remains available.
- The bot stops at 80% of a subscription limit (`max_subscription_use`) and as soon as Claude
  reports paid extra usage (D-072).
- `python -m btcbot.committee check`; `decide` and `spend` say how the AI is billed, and `decide`
  shows the used part of the subscription limits.
### Changed
- A reached usage limit gives the outcome UNAVAILABLE instead of INCOMPLETE.

## [0.7.0] — 2026-12-21 — Phase 7: AI trading committee (live check open)
### Added
- `committee`: one hashed snapshot for all agents, versioned prompts, five independent
  assessments, cross-examination, revision, Head Trader synthesis, score computed by code.
- Claude Haiku 5.5 through the official SDK, behind a provider interface; hard maximum of 20 USD
  per month with worst-case booking before each request (D-008, D-066).
- Comparison of every cited value with the snapshot (D-063).
- Storage of every request, answer and cost (migration 0004), and `verify`, which rebuilds a
  stored decision from the record.
- `python -m btcbot.committee snapshot|decide|spend|show|verify`.
- Contracts `MarketSnapshot`, `AiCall`, `CommitteeOutcome`; config `[committee.ai]`.
- Dependency `anthropic` (official SDK).
### Changed
- `CommitteeDecision` now refuses any trade with a missing agent, a blocker, a score below the
  threshold or no strategy, and any score that is not the weighted support.

## [0.6.0] — 2026-12-21 — Phase 6: news and event intelligence
### Added
- Ten official sources (`events.adapters`): OMB, New York Fed, BEA and FOMC calendars; Fed,
  CFTC, ECB, Bank of England, Bank of Japan and Bitcoin Core feeds (D-048).
- Calendar coverage with a start and an end (migration 0003, D-056).
- `events`: normalisation, asset and venue mapping, rule-based classification, story
  deduplication with independent origins, Event Risk Score and restrictions, release of
  critical events, market reactions, RSS / Atom / iCalendar readers, polite polling service.
- `python -m btcbot.events poll|sources|agenda|assess`.
- `storage.event_repo` and migration 0002 (four `event_*` tables).
- Contracts `EventReport`, `EventRiskAssessment`, `EventReaction`, `EventRelease`,
  `SourceFetch`, `SourceHealth`, `MarketConditions`; config `[events]` extended.
- `core.time.from_local`: wall-clock to UTC, rejecting impossible times.
- 178 event tests (610 total).
### Changed
- New entries are blocked when no calendar is current or no news source was read recently.
  `block_when_calendar_unknown` is now `block_when_events_unknown`.
- Outgoing requests use a generic User-Agent without the project name (D-060).
- `NewsEvent` rejects a publication time after retrieval, and has more fields.
- The planned table `news_events` is replaced by `event_reports` (D-049).

## [0.5.0] — 2026-12-21 — Phase 5: microstructure and liquidity intelligence
### Added
- `microstructure.book`: local order book from snapshot + deltas with integrity checks.
- `microstructure.metrics` / `execution`: spread, depth, imbalance, concentration, slippage,
  impact, and execution adequacy for a proposed size.
- `microstructure.flow`: aggressor volume, CVD, acceleration, trade sizes, exhaustion.
- `microstructure.liquidity`: liquidity changes, stability, walls and what became of them.
- `microstructure.engine`: `MicrostructureAssessment` (five states, quality score, rejection)
  and `LiveStress`.
- `microstructure.confirmation`: breakout and pullback confirmation (nine inputs, 0–100).
- `microstructure.recording`: record raw order flow, replay it through the live code.
- `python -m btcbot.microstructure live|replay`.
- `data.live`: `MarketObserver` and `Tap` hooks; liquidation stream (`allLiquidation`).
- BTC shocks: liquidation spike and unstable BTC book as live supporting factors (D-047).
- Contracts `ExecutionQuality`, `LiquidityWall`, `EntryConfirmation`, `LiveStress`,
  `LiquidationEvent`. Config `[microstructure]` (unvalidated starting values).
- 90 tests (432 total), including a real recorded order book.
### Changed
- `MicrostructureAssessment`: LIQUIDITY_UNSTABLE must recommend rejection; an unsynchronised
  book must not carry book metrics.
- A dropped order-book message now triggers a resubscription.
- `BtcInfluenceEngine.assess` takes optional `live` stress. Without it, results are unchanged
  apart from the wording of two unavailable inputs.

## [0.4.0] — 2026-12-21 — Phase 4: BTC market influence engine
### Added
- `btc_influence.sync`: synchronised closes and returns that never span a gap.
- `btc_influence.relative`: correlation with a minimum sample, beta, relative strength /
  volume / volatility, and the synthetic ETH/BTC cross.
- `btc_influence.shock`: BTC shock detection with direction and cooldown.
- `btc_influence.engine`: influence score 0–100, stance, confirmation and rejection rules,
  with numeric evidence and a list of unavailable inputs.
- `python -m btcbot.btc_influence assess|scan|shocks|verify`.
- `BTCInfluenceAssessment`: `reject_recommended`, `features`, `unavailable_inputs`.
- Config `[btc_influence]` (unvalidated starting values).
- 38 tests (342 total).
### Changed
- `BTCInfluenceAssessment` with stance UNAVAILABLE now **must** require additional
  confirmation.

## [0.3.0] — 2026-12-21 — Phase 3: quant analysis and market structure
### Added
- `quant.series`: `Bars` from confirmed candles, split into gap-free segments; `head(k)`.
- `quant.indicators`: SMA, EMA, RSI, MACD, ATR (+ATR%), Bollinger (bandwidth, %b), VWAP,
  relative volume, momentum, volatility, body ratio, volume acceleration.
- `quant.structure`: swings with HH/HL/LH/LL/EQH/EQL labels, BOS/CHoCH with invalidation,
  exhaustion, support/resistance, consolidation, breakout/breakdown, previous-day and
  intraday high/low.
- `quant.smc`: buy/sell-side liquidity, equal highs/lows, liquidity pools, sweeps (stop
  runs), displacement, fair value gaps, order blocks, premium/discount.
- `quant.analysis`: one entry point with point-in-time `as_of(t)` snapshots and the
  `MarketStructure` contract.
- `regime.classifier`: BULL/BEAR/RANGE plus volatility, expansion/contraction and
  exhaustion labels, with reasons; no regime during warm-up.
- `python -m btcbot.regime analyse|verify`: analysis and lookahead verification over
  stored candles.
- Contracts: zone lifecycle base with `as_of` / `valid_at`; `StructureZone`; invalidation
  fields and `as_of` on `StructureEvent`; `EXHAUSTION`, `DISPLACEMENT`.
- Config `[quant]` and `[regime]` (unvalidated starting values, D-033). Dependency: numpy.
- 89 tests (304 total), incl. plain-Python references, brute-force rule checks and
  lookahead truncation tests.

## [0.2.0] — 2026-12-21 — Phase 2: market data engine
Operating mode: archive + public WS (D-028); REST paths tested, not live-verified.
### Added
- `storage`: SQLite (WAL) connection, forward-only migration runner, migration 0001
  (candles, instruments, funding, open interest, long/short ratio, data-quality events),
  and `MarketRepository` (duplicate detection, conflicting revisions recorded and never
  overwritten, source preference).
- `data.bybit_parse`: the single normalisation point from Bybit payloads to contracts.
- `data.rest_client`: async public REST client with a path allow-list, rate limiter,
  bounded retries, and 403 classification (never retried).
- `data.ws_client`: public WS client with app-level ping, receive timeout, jittered backoff,
  resubscription, bounded close.
- `data.archive` + `data.resample`: trade-archive streaming into 5M candles that follow
  Bybit's kline convention (verified exactly), and exact resampling of complete windows.
- `data.quality`: gap / duplicate / out-of-order checks, stream order guard, freshness
  monitor (fail-closed).
- `data.ingest`, `data.live`, `python -m btcbot.data` CLI (`probe`, `discover`,
  `backfill-archive`, `backfill-rest`, `live`, `quality`).
- Contracts: `LongShortRatio`, `DataQualityEvent`, `QualityIssueKind`, `QualitySeverity`;
  `Instrument.min_notional` is now optional.
- Config `[data]` section; URLs restricted to Bybit public hosts.
- `scripts/verify_archive_vs_mt4.py`: cross-check against Bybit's MT4 kline export.
- 95 tests (215 total); recorded real WS fixtures and official REST doc examples.

## [0.1.0] — 2026-12-21 — Phase 1: architecture and foundations
### Added
- Project skeleton (`pyproject.toml`, uv lockfile, `src/btcbot`).
- `core.time`: UTC enforcement, Bybit epoch-ms conversion, DST-correct Brussels day bounds.
- `contracts`: 25 typed, frozen Pydantic contracts covering market data, events, analysis,
  committee, trading, account, state transitions, backtests and strategy governance,
  with invariant validation.
- `config`: central TOML configuration with the specified initial values, Decimal parsing,
  contradiction checks and a fingerprint.
- `api`: FastAPI `/health` and `/api/v1/config` (read-only).
- Guard tests: layered architecture, acyclic imports, AI isolation from money modules,
  paper-only source scan.
- Documentation set (12 documents).
