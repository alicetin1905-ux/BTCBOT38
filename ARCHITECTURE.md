# ARCHITECTURE

> Status legend used throughout: **Implemented** = code exists and is tested in this repository.
> **Planned** = designed here, not yet built. Nothing marked Planned works yet.

## 1. Context and starting point

The repository was empty when Phase 1 began (2026-12-21): no commits, no branches, no code.
There was no existing functionality to preserve, so this is a greenfield architecture.
See `IMPLEMENTATION_PLAN.md` §Phase 1 audit for the evidence.

The system is a **paper-trading-only** crypto trading intelligence platform for Bybit USDT
perpetuals. It must never place a real order. The paper-only rule is enforced in code
(§8), not just stated in docs.

## 2. Design principles

1. **Quant and AI are separate.** Deterministic code computes indicators, structure,
   sizing and risk. AI interprets and challenges evidence. AI never computes a size, a
   balance or a limit.
2. **The Risk Engine is the only thing that can approve a trade.** The state machine has
   no path to `ENTRY_PENDING` that skips `RISK_APPROVAL`. A test checks this.
3. **One source of truth per critical value** (§6).
4. **Point-in-time correctness.** Every analytical object carries the time it became
   *known*. Containers reject objects known after their `as_of`. This is how lookahead is
   prevented.
5. **Contracts at every boundary.** Modules exchange frozen, validated Pydantic models.
   Invalid data fails at the boundary, not deep inside a calculation.
6. **Fail closed.** Missing, stale or unsynchronised data → NO TRADE, never a guess.

## 3. System pipeline

```mermaid
flowchart LR
    subgraph Ingest["Data layer"]
        WS[Bybit public WebSocket] --> DE[Market Data Engine]
        REST[Bybit public REST] --> DE
        ARC[Bybit public archives] --> DE
        NEWS[News / calendar sources] --> EV[Event Intelligence]
        DE --> DB[(Storage)]
    end
    subgraph Analysis["Deterministic analysis"]
        DE --> Q[Quant Engine<br/>indicators, structure, SMC]
        Q --> RG[Regime Classifier]
        Q --> BTC[BTC Influence]
        DE --> MS[Microstructure]
        RG & BTC & MS & EV --> SNAP[Decision Snapshot<br/>immutable, timestamped]
    end
    subgraph Decide["Decision layer"]
        SNAP --> ST[Strategy Engine<br/>A/B/C/D]
        ST -->|candidate| CM[AI Committee<br/>5 agents]
        CM --> SUP[Trade Supervisor]
    end
    subgraph Money["Risk and execution"]
        SUP --> RE[Risk Engine<br/>sole sizing authority]
        ACC[Account Engine] --> RE
        RE -->|RiskApproval| SM[Trade State Machine]
        SM --> PX[Paper Execution]
        PX --> ACC
    end
    subgraph Learn["Records and learning"]
        SM --> MEM[Trade Memory]
        PX --> MEM
        MEM --> REP[Reports]
        MEM --> CH[Strategy Challenger<br/>proposals only]
    end
    WD[Watchdog] -.blocks entries.-> RE
    API[FastAPI] --> DASH[React dashboard]
```

AI cost control: strategies and quantitative filters run first. The committee is called
only for candidates that pass them, never on every tick.

## 4. Module dependency map

Packages sit in ranked layers. A package may import only packages of a **strictly lower**
rank. `tests/test_architecture.py` enforces this and also checks that:

- every package is registered in the map,
- there are no import cycles,
- AI-facing packages (`committee`, `supervisor`, `challenger`, `strategies`, `trial`) never import
  `account`, `risk`, `execution` or `state`.

| Rank | Package | Responsibility | Phase | Status |
|---:|---|---|---|---|
| 0 | `core` | Time primitives (UTC, Brussels day bounds) | 1 | **Implemented** |
| 1 | `contracts` | All typed data contracts and the state transition table | 1 | **Implemented** |
| 2 | `config` | Central Configuration Manager: load, validate, fingerprint | 1 | **Implemented** |
| 3 | `storage` | SQLite persistence, migrations, integrity checks | 2 | **Implemented (market data tables)** |
| 4 | `data` | Bybit REST/WS/archive clients, normalisation, validation | 2 | **Implemented** (REST live-unverified, see §9) |
| 5 | `quant` | Indicators, swings, BOS/CHoCH, SMC, breakout math | 3 | **Implemented** |
| 6 | `regime` | Market regime classifier; analysis CLI | 3 | **Implemented** (BTC and event inputs in Phases 4/6) |
| 7 | `btc_influence` | BTC structure, shocks, correlation, influence score | 4 | **Implemented** (dominance not used, D-036) |
| 7 | `microstructure` | Order book, trade flow, CVD, walls, slippage | 5 | **Implemented** |
| 7 | `events` | News/calendar ingestion, dedup, verification, event risk score, reactions | 6 | **Implemented**; official sources only (D-048) |
| 8 | `strategies` | Strategy interface and strategies A–D | 8 | **Implemented**; none validated |
| 8 | `committee` | Five-agent committee, debate, scoring | 7 | **Implemented**; checked with the real model |
| 9 | `supervisor` | Trade Supervisor review | 11 | **Implemented**; checked with the real model |
| 10 | `account` | Account Engine: balance, equity, margin, PnL | 9 | **Implemented** |
| 11 | `risk` | Risk Engine: sizing, limits, daily lock, portfolio exposure | 9 | **Implemented** |
| 12 | `state` | Trade state machine with persistence and audit | 9 | **Implemented** |
| 13 | `execution` | Paper execution: fills, fees, slippage, funding, TPs | 9 | **Implemented** |
| 14 | `tournament` | Strategy leaderboard, ablation, promotion governance | 8 | **Implemented** |
| 15 | `backtest` | Historical simulation, validation, final test, report | 10 | **Implemented** |
| 16 | `memory` | Trade memory, similar setups, counterfactuals, calibration | 11 | **Implemented** |
| 16 | `trial` | AI trial: strategies written by an AI, its trades, two accounts apart | after 13 | **Implemented**; not yet run with the real model |
| 17 | `challenger` | Strategy Challenger (writes proposals and experiments, never strategies) | 11 | **Implemented** |
| 18 | `reporting` | Values of the dashboard; daily, weekly and monthly reports (Brussels time) | 12 | **Implemented** |
| 18 | `watchdog` | Health checks; says whether new entries are allowed | 12 | **Implemented** |
| 19 | `orchestrator` | Follows the market, judges every coin, and takes a candidate to a paper trade | 12/13 | **Implemented** |
| 20 | `api` | FastAPI HTTP layer | 1 (min.) / 12 | **Implemented** (read-only) |

The frontend (`frontend/`, React + TypeScript) consumes only `api`. Its built files are in
`src/btcbot/api/static` (D-121).

Where the ranks put a module in order matters for these:
- `risk` (11) imports `account` (10). Equity comes from the Account Engine; sizing comes
  from the Risk Engine.
- `backtest` (15) imports `risk` and `execution`, so backtests use the **same** risk and
  execution code as paper trading. There is no separate copy that could drift. It also imports
  `tournament` (14) to hand its verdicts to the strategy register (D-104).
- `memory` (16) replays studies and follows alternatives with the code of the backtest, and `challenger` (17)
  reads its lessons (D-106). The supervisor (9) sits below both: the caller hands it the comparable setups.

## 5. Contracts (implemented)

All contracts are in `src/btcbot/contracts/`. They are frozen (immutable), reject unknown
fields, reject float inputs for money (Decimal or exact strings only), and require
timezone-aware timestamps that are normalised to UTC. Field-level detail is in
`DATA_DICTIONARY.md`.

| Module | Contracts | Invariants enforced at construction |
|---|---|---|
| `market` | Candle, Ticker, Instrument, OrderBookSnapshot, OrderBookUpdate, PublicTrade, FundingRate, OpenInterest | OHLC consistency; candle grid alignment; book sorted and not crossed; source must be a real Bybit source (there is no "synthetic" source) |
| `events` | EventReport, NewsEvent, SourceFetch, SourceHealth, EventRiskAssessment, EventRelease, EventReaction, MarketConditions | No direction field anywhere; social media cannot be CONFIRMED without corroboration; a repeat cannot corroborate its own original; publication not after retrieval; unknown risk is never NONE; a venue outage is always NO_TRADE |
| `analysis` | MarketRegime, SwingPoint, MarketStructure, LiquidityLevel, MicrostructureAssessment, BTCInfluenceAssessment | No swing or structure event confirmed after `as_of`; zones carry a detection rule and an invalidation; an unsynchronised book cannot report pressure; BTC opposition forces extra confirmation |
| `committee` | MarketSnapshot, AiCall, AgentAssessment, DebateEntry, CommitteeDecision | The snapshot id is the hash of its content; only the Risk agent can veto; a veto forces NO_TRADE; a trade needs all five agents in both rounds, a score at or above the threshold, a strategy and no blocker; the score must be the weighted support |
| `trading` | StrategySignal, TradeProposal, RiskApproval, PaperOrder, PaperPosition, AccountSnapshot, StateTransition | Bracket ordering; approval only if every check passes and margin = notional/leverage; **stop can never be widened**; **no adding to a position**; `execution_mode` is always `"paper"`; only legal state transitions |
| `research` | StrategyVersion, StageResult, BacktestResult | APPROVED requires all 8 validation stages passed plus a named human approver; net = gross − fees − funding − slippage |

## 6. Single sources of truth

| Value | Owner | Enforcement |
|---|---|---|
| Configuration | `config` (`load_config`) | Implemented. Validated at startup; app refuses to start if invalid |
| Timestamps / UTC conversion | `core.time` now; `data` for exchange timestamps | Implemented (primitives) |
| Position size | `risk` → `RiskApproval`, and `RiskEngine.fit` at the fill | Implemented. No other package calculates a size |
| Account equity | `account` → `AccountSnapshot.equity` | Implemented. Derived from the ledger and the last prices. The stored last valuation only starts the next day |
| Indicators | `quant` | Phase 3 |
| Position state | `state.machine` + `ALLOWED_TRANSITIONS` | Implemented. State and audit record are written together |
| Strategy version | `tournament` registry → `StrategyVersion` | Implemented; append-only in the database |

## 7. Time rules

- Everything is stored in UTC. Naive datetimes are rejected. Raw epoch ints are rejected
  by contracts; adapters must convert explicitly with `core.time.from_epoch_ms` (Bybit
  sends milliseconds).
- Calendar rules (3 trades/day, daily loss lock, reports) use `reporting.timezone`
  (Europe/Brussels). `local_day_bounds` handles DST days of 23 and 25 hours (tested).
- Every market record keeps `source_ts` (from the exchange) and `ingest_ts` (when we
  received it).

## 8. Paper-only enforcement (implemented)

- `execution.mode` in config accepts only the literal `"paper"`.
- `PaperOrder`, `PaperPosition` and `AccountSnapshot` pin `execution_mode` to `"paper"`.
- `btcbot.PAPER_TRADING_ONLY = True` has no setter or switch.
- `tests/test_paper_only.py` fails the build if source or config contains Bybit private
  endpoints (`/v5/order/`, `/v5/position/`, `/v5/account/`, `/v5/asset/`), request-signing
  headers, `api_secret`, `ccxt`, `pybit`, or the private WebSocket stream.
- There are no credential settings anywhere in config.
- `account`, `risk`, `state` and `execution` import no network library and not `btcbot.data`; a test
  checks the imports, and another runs a complete trade with sockets disabled (Phase 9).

## 9. Market data (Implemented in Phase 2)

Sources, measured from the cloud development environment on 2026-12-21:

| Source | Reachable here | Used for | Module |
|---|---|---|---|
| `wss://stream.bybit.com/v5/public/linear` | **Yes** | Live tickers, klines, order book, trades | `data.ws_client`, `data.live` |
| `https://api.bybit.com` (and api.bytick.com) | **No**: HTTP 403, CloudFront geo-block | Instruments, historical klines, funding, OI, long/short, gap recovery | `data.rest_client` |
| `https://public.bybit.com/trading/` | **Yes**: daily trade files from 2020-03-25 | Historical candles (aggregated from trades) | `data.archive` |
| `https://quote-saver.bycsi.com/orderbook/linear/` | **Yes**: from 2023-01-18 | Historical order books | Not used yet: candidate for Phase 10 (D-045) |

Whether REST is reachable depends on **where the system runs**. Check it on the deployment
host with `python -m btcbot.data probe`.

### Data flow
```mermaid
flowchart LR
  WS[Bybit public WS] --> WSC[ws_client: ping, timeout, reconnect, resubscribe]
  WSC --> LIVE[live: route by topic]
  REST[Bybit REST] --> RC[rest_client: allow-list, rate limit, retries, 403 classification]
  ARC[public.bybit.com trades] --> AR[archive: stream gzip → 5M bars, Bybit convention]
  LIVE --> P[bybit_parse: payload → contract]
  RC --> P
  P --> G[order guard + freshness monitor]
  G --> ING[ingest: confirmed bars only, series checks]
  AR --> RS[resample: complete windows only] --> ING
  ING --> REPO[(storage: candles, quality events, ...)]
  G -->|entries_allowed| GATE[fail-closed entry gate]
```

Rules the data layer enforces:
- **One normalisation point.** Every payload becomes a contract in `data.bybit_parse`. A
  malformed message becomes an `INVALID_RECORD` event and is dropped, never repaired.
- **Confirmed bars only** are persisted (D-017). Forming bars stay in memory.
- **No overwrite** (D-018). Duplicates are counted; differing revisions are rejected and
  logged as `REVISION_CONFLICT`.
- **No invented data.** Gaps are detected and logged as `GAP`, never filled with synthetic
  bars. Archive flat bars for windows without trades are not invented: they are Bybit's own
  kline convention, verified exactly (D-019). Bars whose open cannot be known are skipped.
- **Fail-closed freshness** (D-023). Per stream kind there is a limit (`[data]` config:
  ticker 30 s, kline 90 s, order book 10 s, trades 120 s). A stream never received counts as
  stale. `LiveMarketData.entries_allowed()` is false while any subscribed stream is stale.
- **Reconnect resets snapshot state.** Ticker deltas and order-book snapshots only make sense
  relative to the snapshot on the same connection, so they are cleared on reconnect.
- **Public endpoints only.** Config validation restricts the URLs to Bybit public hosts.
  The REST client refuses any path outside its `/v5/market/` allow-list, and the WS client
  refuses `/private` URLs.

Funding-rate and open-interest **history** are only available via REST. Wherever REST is
blocked, those inputs are unavailable. They are never estimated.

## 9a. Quant analysis (Implemented in Phase 3)

```
confirmed candles ─▶ quant.series.Bars ─▶ quant.indicators.compute ─┐
 (storage)           (gap-free segments)                             ├▶ quant.structure ─▶ quant.smc
                                                                     │   (swings, BOS/CHoCH,   (liquidity,
                                                                     │    S/R, boxes, PDH/PDL)  FVG, OB, …)
                                                                     └──────────────┬───────────┘
                                                      quant.analysis.Analysis.as_of(t) ─▶ regime.classifier
```

- **Point-in-time by construction.** One causal pass per segment: at bar *i* only bars ≤ *i*
  are used, and every detection or invalidation is stamped with the close of bar *i*.
  `Analysis.as_of(t)` returns exactly what was known at *t*. The truncation test
  (`analyse(first k bars).as_of(T) == analyse(all).as_of(T)`) passes on synthetic walks and
  on 60 days of real BTCUSDT data in all six timeframes.
- **Gaps** split the series; nothing crosses a gap (D-031).
- Indicators are float64 features; structure levels are exact `Decimal` prices (D-030).
- Batch analysis of 60 days of 5M bars (17,280) takes about 2.5 s. Incremental per-bar
  updates for the live loop are left to the orchestrator (Phase 9+).

## 9b. BTC influence (Implemented in Phase 4)

`btc_influence.engine.BtcInfluenceEngine.assess(symbol, direction, t)` returns a
`BTCInfluenceAssessment`. It reads Phase 3 analyses of BTCUSDT (5M / 15M / 1H / 4H) and
1H analyses of the target and ETHUSDT, all as known at `t`.

- `sync` joins series on `open_time`; `relative` computes cross-market metrics; `shock`
  detects BTC shocks; `engine` combines them into the score.
- It is context only. It cannot import `risk`, `account`, `state` or `execution`, and its
  contract has no approval, size or leverage field (D-038).
- The consumers (committee, strategies, Risk Engine, supervisor, dashboard) do not exist
  yet. Each will read this contract when it is built (Phases 7, 8, 9, 11, 12).

## 9c. Microstructure (Implemented in Phase 5)

```
Bybit WS ─▶ data.live (parse, order guard) ──MarketObserver──▶ microstructure.engine
                │  ▲ resubscribe when the book is lost            │ book · flow · liquidity
                └─ tap ─▶ recording (.jsonl.gz) ─▶ replay ────────┘
                                                                  ├─▶ MicrostructureAssessment
 closed candles ─▶ quant ─▶ candle_evidence ─▶ confirmation ◀─────┤
                                    EntryConfirmation             └─▶ LiveStress ─▶ btc_influence
```

- `data` defines the `MarketObserver` protocol and `microstructure` implements it, so the
  lower layer never imports the higher one. `LiveStress` is a contract, because
  `btc_influence` and `microstructure` share a rank and may not import each other.
- **Any hole is reported** (malformed, out-of-order or missing message). A book with a hole
  is cleared and resubscribed; trade windows start again.
- **Live and replay share one code path**, so a recorded moment can be re-assessed exactly.
- Order books come only from received or recorded messages. A test checks that nothing in
  the package can build one from candles.
- It is context only. It cannot import `risk`, `account`, `state` or `execution`.


## 9d. News and events (implemented in Phase 6)

```
source adapter ─▶ service (hosts, limits, back-off) ─▶ normalise ─▶ event_reports (append-only)
                          └▶ event_fetches (health)                      │ known at t
 EventRiskAssessment ◀── risk ◀── stories: dedup, origins, verification ◀┘
   score 0–100, restriction, next block, unknowns     reaction ─▶ event_reactions
```

- Everything after `event_reports` is a function of what was retrieved by `t`.
- `events/adapters.py` holds one adapter per source with its terms; `[events] enabled_sources`
  switches them on. A calendar states the period in which it is complete. Entries are blocked
  unless current calendars cover every major release now and in the next block window.
- Restrictions: NONE < CAUTION < BLOCK_NEW_ENTRIES < NO_TRADE. The consumers (Phases 8–9)
  must obey them; open positions stay managed in every state.
- The regime label EVENT_DRIVEN is added by `events.risk.with_event_label`, because `regime`
  (rank 6) may not import `events` (rank 7).
- `events` and `microstructure` share a rank. Spread, depth and volatility reach the
  stability check through the `MarketConditions` contract; the orchestrator will supply it.

## 9e. Strategies and tournament (implemented in Phase 8)

```
closed bars, BTC influence, events, order book
        │  History.at(t): cut at the last closed bar, read-only, one snapshot id
        ▼
  StrategyContext ──► the nine strategies    (cannot see each other)
        │                     each: LONG, SHORT or NO TRADE, with reasons
        ├─ live ───► desk: approved versions only ──► committee snapshot
        └─ history ► replay: fills with one cost model ──► one ledger per strategy
                                   └► leaderboard, ablation, stored run
```

| Module | Role |
|---|---|
| `strategies/context` | What is known at one moment, the same for all strategies |
| `strategies/base` | The interface and all shared checks (D-075) |
| `strategies/breakout`, `trend`, `sweep`, `momentum` | Only the setup of each strategy |
| `strategies/drift`, `superflip`, `chandelier`, `follow`, `atlas` | Slower ideas of the research after Phase 13, on 4H, 2H and 1H candles (RESEARCH_LOG.md) |
| `strategies/atlas_score` | The score of the owner's dashboard ATLAS, equal to its original code |
| `tournament/fills` | What a signal would have become on the following 5M bars (D-078) |
| `tournament/replay` | Every strategy, and every variant without one module, on the same moments |
| `tournament/performance` | Figures in R, confidence interval, ranking (D-079) |
| `tournament/governance` | Versions, evidence, approval by a person (D-080) |
| `tournament/desk` | From live signals to committee candidates (D-081) |

- A strategy that crashes is counted as an error and does not touch the others.
- A run has an id made from code version, settings, data, period and strategies. Running it again
  with another result is refused as not reproducible.
- `strategies` and `tournament` cannot import account, risk, execution or state.
- A strategy with `trails` has no targets. Its own line (`exit_line`) moves the stop at each close, only towards the
  price. This exists in the backtest only; the Risk Engine refuses such a trade everywhere else (D-141).

## 9f. Risk, account, state and paper execution (implemented in Phase 9)

```
signal ─► execution.propose ─► TradeProposal ─┐
committee, events, BTC, regime, 1H bars ──────┤
account, open and pending trades ─────────────┴► RiskEngine.judge ─► RiskApproval
                                                    │ refused ► REJECTED, with every reason
                                                    ▼ approved
MarketStep (closed bar, or seconds of trades) ─► PaperEngine.step
     funding ► entry (RiskEngine.fit: size again at the real price) ► stop before target
     ► ledger, fills, orders, position, state ► equity ► daily lock      = one transaction
```

| Module | Role |
|---|---|
| `account/engine` | Accounting model, trading day, daily lock (RISK_SPECIFICATION.md §7, §10) |
| `risk/sizing` | Exact arithmetic for size, costs and liquidation distance |
| `risk/portfolio` | Exposure, open risk, correlation, stress |
| `risk/engine` | All checks, the tier, the size, and the last check at the fill |
| `state/machine` | What must be true for each transition |
| `execution/engine` | Simulated orders and fills, restart |
| `execution/proposals` | From a signal to prices on the tick grid |
| `storage/paper_repo` | One transaction per change; refuses a process with old state |

- The engine receives market data as `MarketStep` and cannot fetch any. History and live data use
  the same code: the backtester of Phase 10 uses this engine.
- A database holds one account: `PAPER`, or `STUDY` for simulated history (D-087). It cannot change.
- Whether a strategy is approved is read from the registry, not taken from the proposer.
- Nothing connects live data, the committee and this engine yet (orchestrator).

## 9g. Historical simulation and validation (implemented in Phase 10)

```
stored candles ─► signals (every strategy and 42 neighbours, every 5M close; parallel, cached)
                      │
                      ▼
       propose ─► Risk Engine ─► paper engine on a STUDY account ◄── bars, slippage, contract steps
                      │  one account per strategy, per neighbour, per cost scenario, and one for all
                      ▼
 figures ─► walk-forward, overfitting, costs, Monte Carlo, regimes ─► verdict per stage ─► report
                      │ only if all of them pass
                      ▼
              final test period (once per version) ─► strategy register ─► a person decides
```

| Module | Role |
|---|---|
| `data/monthly` | 5M candles from Bybit's monthly export, 2020 to January 2025 (D-094) |
| `backtest/signals` | Signals per part of the period, with a file cache keyed by code, data and settings |
| `backtest/market` | Bars as `MarketStep`, slippage and contract steps from earlier candles only (D-099, D-100) |
| `backtest/simulate` | One account in order of time, on the engine of Phase 9 (D-095) |
| `backtest/metrics`, `statistics` | Figures, confidence intervals, Monte Carlo, overfitting (D-102) |
| `backtest/validation` | Walk-forward and the verdict per stage, with the limits of `[validation]` (D-097) |
| `backtest/study` | The complete run, the final test (D-098) and the leakage check |
| `backtest/report` | One HTML page without outside files, and CSV |
| `backtest/watch` | Strategies followed on live prices without trades, with `signals` and `simulate` of the studies (D-145 to D-148). The market process runs it every hour in a separate process and stores what it gives |

- The run id is a hash of code, data, settings, coins and period. The same id with another result
  is an error, not a new row.
- The simulated accounts live in memory. The paper account cannot be reached from here.

## 9h. Memory, supervisor and challenger (implemented in Phase 11)

```
committee CANDIDATE → proposal → supervisor: 7 rules, then one model ─► review
                                                                        │ can only refuse or lower
                                   Risk Engine (final authority) ◄──────┘
                                        │ approved or refused, with all inputs stored
paper account ──► memory.collect: one unchangeable record per decision
stored study ───► memory.history: the same, only if its trades come out identical
                       │ later, when the result is known
                       ├─► results, alternatives (10 fixed ones), lessons, calibration
                       └─► similar setups, as known at the moment of asking ─► supervisor
stored study + lessons ─► challenger: weaknesses → proposals (text and numbers)
proposal ─► experiment: stored as an attempt ─► complete validation as a new version ─► register
                                          final test, paper trading and approval stay with a person
```

| Module | Role |
|---|---|
| `supervisor/rules` | One finding per area: evidence, disagreement, comparable setups, market, execution, news, validation. Unknown is NO_TRADE |
| `supervisor/engine`, `prompts` | Asks the model only when the rules allow the trade. It can make the verdict stricter, never milder. No usable answer is NO_TRADE |
| `memory/collect` | Records from the tables that were written at the decision. The id is the hash of the content |
| `memory/alternatives` | Makes the levels of ten alternatives from the record alone, then follows them with the rules of the tournament |
| `memory/similar`, `calibration`, `report` | Samples with their size, interval and limits; below the minimum no average is given |
| `memory/history` | Puts the decisions of a stored study in the memory. Reads nothing after its development period |
| `challenger/weakness` | Parts of the trades that lose more than chance explains, and proposals about them |
| `challenger/experiment` | Tests a proposal next to the active version, which is not touched |

The model call of the supervisor uses the budget, limits and ledger of the committee
(`committee/requests.py`).

## 9i. Market process, health, dashboard and reports (implemented in Phase 12)

```
Bybit public streams ─► market process (the only writer) ─► SQLite ─► API (read-only) ─► browser
                          │ every 2 s: last state, heartbeat           │ versions per section
                          │ every minute: one measurement per coin     └─ WebSocket: "risk changed"
                          │ after each 5M close: a judgement of every coin, in separate processes
                          ├ news and calendars, repair of candles, contract specifications
                          ├ every minute: 18 health checks, changes are stored
                          └ after a period ended: its report, once
```

| Module | Role |
|---|---|
| `orchestrator/desk` | The parts above. Each one goes on when another fails. A scan with a candidate goes to the trading loop (9j) |
| `tournament/scan` | One coin at one moment, with the same context and strategies as the committee's snapshot |
| `watchdog/checks` | One small check each. What cannot be checked is UNKNOWN and blocks like a failure |
| `reporting/figures`, `views` | One calculation for the dashboard and the reports, so they cannot differ |
| `reporting/periods` | Days, ISO weeks and months in Brussels, also of 23 and 25 hours |
| `reporting/build`, `make`, `render` | The sections of §25, each with its basis: paper account, observed, simulation or hypothetical |
| `api/sections`, `stream` | One answer per section with a version; only the version travels over the WebSocket |
| `core/logs` | JSON lines; keys, tokens and passwords are hidden |

The browser replaces a whole section when its version changed. It never adds a message to a list, so a repeated,
late or lost message cannot show a trade twice.

## 9j. Trading loop (implemented in Phase 13, paper only)

```
scan with a candidate ─► health, room, specifications, judged before? ─► committee ─► a second look at the market
   ─► price still fits? ─► supervisor ─► Risk Engine ─► entry order of the paper engine ─► trade memory
every public trade ─► steps of 5 seconds ─► paper engine: entries, stops, targets, funding
```

| Module | Role |
|---|---|
| `orchestrator/trading` | The upper line. One candidate at a time. Whatever breaks, there is no trade. Every candidate leaves one record that says where it ended and why |
| `orchestrator/following` | The lower line. A missed period is judged with the 5M bars that exist. In doubt it counts against the account. A waiting entry does not survive it |
| `reporting/audit` | Recalculates the risk rules from stored orders, fills and ledger, without any code of the Risk Engine or the paper engine |

Both lines run next to each other, so a meeting of the committee never delays a stop. The model is opened only for a
candidate that passed everything before it. The supervisor's rules and the Risk Engine do not depend on an AI answer.

## 9k. AI trial (paper only, D-154 to D-171, D-180)

```
candles since 2020 ─► AI reads, coin by coin ─► AI writes strategies ─► code tests them ─► AI improves (3 rounds) ─► playbook
close of a candle ─► signals of the playbook, or every 4 hours ─► AI decides ─► second reader ─► first close after the answer
   ─► shared checks of every strategy ─► account AI          the same signals, without the AI ─► account RULES
every 4 hours, after that ─► AI must choose one trade, no second reader ─► first close ─► the same checks ─► account PRACTICE
```

| Module | Role |
|---|---|
| `trial/cycle` | The phase of the halving cycle at a moment, with only what was known then |
| `trial/clusters` | Estimated liquidation levels from open interest, at a moment, with only what was known then |
| `trial/liquidations` | Real and estimated liquidations as text and for the dashboard, and whether they agree |
| `trial/language` | The fixed words of a strategy. Text of the AI is looked up, never run |
| `trial/rules` | A strategy or a trade of the AI in the form of a normal strategy, so that every shared check applies |
| `trial/history` | Signals and tests, with `signals` and `simulate` of the studies. Live and test go through the same functions. One year per piece of work, each on an account of its own |
| `trial/material` | Candles and market as text, up to a given moment and not further |
| `trial/prompts`, `mind` | Versioned questions and strict answers, over the line and budget of the committee |
| `trial/strategist`, `trader` | The first and the second line above |
| `trial/account` | The accounts, recalculated from what was decided |
| `orchestrator/trial` | Does it live, in processes that end after each round. Strategies are written in a task of its own next to it |

`orchestrator/liquidations` stands before the order book engine on the live stream: it passes every message on, keeps each liquidation and
notes from when to when the stream was heard. The upkeep loads hourly open interest: all of it before strategies are written, then the new hours.

What was written and decided cannot be changed; only results are recalculated. The simulated accounts use the Risk Engine through
`backtest/simulate`. The paper account, proposals and the strategy register cannot be reached from here.

### The view "What it is waiting for" (D-176, D-177)
`trial/plan.py`, every five minutes in the process of the calculations, only for the dashboard. It reads candles, estimates and news, and writes one row of `latest_views`.
The open 4H candle counts for the trend only when it closes together with the candle of the strategy.

## 9l. Launcher (D-172 to D-175)
`scripts/launcher.py` is outside the package and imports nothing of it. macOS keeps it running; it keeps `btcbot.orchestrator` and `btcbot.api` running, and follows the branch `main`.
It reads one row of the database (the heartbeat) and writes `data/launcher.json`. Before a change of the database it makes a copy, only while both programs are stopped.

## 9m. The dashboard on a phone (D-179)
`scripts/phone.py` is outside the package and imports nothing of it. It lets Tailscale pass the dashboard on inside the owner's network and writes the names of this computer to
`dashboard_names.txt` next to the database. `api/names.py` reads that file at every request. The dashboard itself still listens on 127.0.0.1 only.

## 10. Database design (tables of Phases 2–13 implemented)

SQLite (WAL mode) through a thin repository layer with numbered SQL migrations. Decimal
values are stored as TEXT so they round-trip exactly. Timestamps are stored as INTEGER
UTC epoch milliseconds.

**Created in Phase 2** (migration 0001; column detail in DATA_DICTIONARY.md):
`schema_migrations`, `instruments`, `candles` (key also includes `source`, so sources never
overwrite each other), `funding_rates`, `open_interest`, `long_short_ratio` (added) and
`data_quality_events`; migration 0002 the four `event_*` tables; migration 0004 the four
committee tables; migration 0005 the five strategy tables; migration 0006 the paper trading
tables; migration 0007 the five backtest tables; migration 0008 the six tables of Phase 11; migration 0009 the five of Phase 12; migration 0010 `candidate_outcomes`; migration 0011 the four `watch*` tables; migration 0012 the five `trial*` tables; migration 0013 `liquidations` and `liquidations_heard`; migration 0014 `practice_decisions` and `practice_entries`.

| Table | Key | Purpose | Phase |
|---|---|---|---|
| `schema_migrations` | version | Applied migrations | 2 |
| `instruments` | symbol, retrieved_at | Contract specifications over time | 2 |
| `candles` | symbol, timeframe, open_time, source | OHLCV; UNIQUE key stops duplicates | 2 |
| `funding_rates` | symbol, funding_time | Funding history | 2 |
| `open_interest` | symbol, ts, interval | OI history | 2 |
| `data_quality_events` | id | Gaps, duplicates, stale feeds, disconnects | 2 |
| `event_reports` | source_id, item_id, revision | Publications as retrieved, append-only. Stories, verification and risk are derived from them, not stored (D-049) | 6 (created) |
| `event_fetches` | id | Every read attempt: evidence for source health | 6 (created) |
| `event_releases` | event_id, released_at | When a critical event stopped blocking | 6 (created) |
| `event_reactions` | event_id, symbol | Measured market reaction; never overwritten | 6 (created) |
| `committee_snapshots` | snapshot_id (content hash) | Immutable inputs available at decision time | 7 (created) |
| `ai_calls`, `ai_texts` | call_id; text hash | Every request, its raw answer and its cost; also the budget ledger (D-066) | 7 (created) |
| `committee_decisions` | decision_id | The full decision with assessments, debate and settings used | 7 (created) |
| `strategy_versions`, `validation_runs`, `strategy_status` | version; run_id; seq | Fixed versions, their evidence and their status history. Append-only | 8 (created) |
| `tournament_runs`, `tournament_trades` | run_id | Results and one journal per strategy | 8 (created) |
| `trade_proposals`, `risk_approvals` | proposal_id | Proposals, and the Risk Engine's answer with the account and exposure at that moment | 9 (created) |
| `trade_states`, `state_transitions` | entity_id; append-only | Current state, and the audit trail of every change | 9 (created) |
| `paper_account`, `paper_orders`, `paper_positions`, `paper_fills`, `paper_marks` | ids | Paper execution; last price per coin | 9 (created) |
| `account_ledger` | append-only | Every cash movement: PnL, fee, funding | 9 (created) |
| `daily_risk_state` | trading_day (Brussels) | Start-of-day equity, trades, lock. Survives restarts; the database refuses a reset | 9 (created) |
| `backtest_runs`, `backtest_trades`, `backtest_equity` | run_id | Complete studies, their journals and daily curves. Append-only | 10 (created) |
| `holdout_uses`, `holdout_results` | strategy, version, parameters | Every look at the final test period, once per version. Append-only | 10 (created) |
| `decision_records`, `decision_outcomes` | content hash; record, alternative | Every decision with what was known then, and what followed. Append-only | 11 (created) |
| `supervisor_reviews` | proposal_id | One review per proposal. Append-only | 11 (created) |
| `change_proposals`, `experiments`, `experiment_results` | ids | Hypotheses, every attempt to test one, and the outcome. Append-only; never applied automatically | 11 (created) |
| `latest_views` | component, symbol | Last state and heartbeats, for display and health only. Overwritten | 12 (created) |
| `market_samples`, `coin_scans` | symbol, moment | One measurement a minute; one judgement per 5M close | 12 (created) |
| `health_changes` | seq | Every change of a health check. Append-only | 12 (created) |
| `period_reports` | content hash | Reports; one final report per period. Append-only | 12 (created) |

Order books and public trades go to recording files instead of tables (D-045).

Append-only tables (`state_transitions`, `account_ledger`) are never updated in place.
Balances are derived from the ledger.

## 11. Module failure modes (summary)

| Module | Failure | Required behaviour |
|---|---|---|
| data | WS disconnect, gap, stale feed, REST 403/429 | Mark data stale → watchdog blocks entries; keep managing open positions; recover |
| microstructure | Lost message, stale or delayed feed | Book cleared, resubscribe. State `DATA_UNAVAILABLE`/`LIQUIDITY_UNSTABLE` (enforced by contract) |
| events | Source down, or no calendar for the coming period | Event risk *unknown* is treated as elevated, never as "no risk". Without a macro calendar new entries are blocked |
| committee | AI timeout, refusal, invalid output, no key, budget spent | No complete set of answers → NO_TRADE (implemented). Risk controls are unaffected |
| supervisor | Unknown input, no or late answer, no fact behind an approval | NO_TRADE (implemented). Without a review the Risk Engine refuses |
| risk / account | Missing information; incomplete record; another process wrote | Refuse the trade; refuse to start; refuse the step and load again (implemented) |
| state | Restart or crash | Everything is reloaded; a step is stored completely or not at all; the day is not reset (implemented) |
| market process | Stopped or silent for 15 s | The watchdog blocks new entries; the dashboard shows the last values as out of date (implemented) |
| api | A section fails | That section says why; the others go on (implemented) |
| config | Invalid or contradictory | Process refuses to start (implemented) |

## 12. AI integration (implemented in Phase 7, checked with the real model)

```
gather → build_snapshot → filters ──blocked──────────────► NO_TRADE (no request, no cost)
                              │ open
              limits and budget ──reached────────────────► NO_TRADE
                              │
   5 first assessments (parallel, cannot see each other)
                              │ any missing, veto, all NO_TRADE ► NO_TRADE
   5 cross-examinations → 4 revisions → Head Trader
                              │
   code: support × weights, threshold, veto ─────────────► CANDIDATE or NO_TRADE
```

| Module (`committee/`) | Role |
|---|---|
| `gather`, `snapshot` | One view per decision from closed bars, BTC influence, events and microstructure; lists what is missing; decides which directions are open |
| `prompts` | Versioned instructions and answer formats; a test pins their hash |
| `provider`, `providers` | Interface and cost calculation; opens the provider chosen in the configuration |
| `claude_code_provider` | Default: the user's own subscription. One `claude -p` run per question, without tools, files, settings or API keys; watches the limits (D-070 to D-072) |
| `anthropic_provider` | API key: the official SDK without tools or hidden retries |
| `replies` | Strict parsing, and comparison of every cited value with the snapshot (D-063) |
| `scoring` | Support, weighted score, disagreements (D-062) |
| `engine` | The rounds, retries, limits and time-outs |
| `replay` | Runs a stored decision again with the recorded answers and compares the result |

- Models give opinions only. They get no tools, no account data and no way to size a trade, and
  the package cannot import `account`, `risk`, `execution` or `state`.
- Headlines and other agents' texts are declared to be material, not instructions. The harm of a
  successful injection is limited: it can influence opinions, not rules, budget or permissions.
- Another provider needs one class with `complete()`, a price list and a value in the
  configuration.

## 13. Deployment (implemented in Phase 12)

`compose.yaml` runs two containers from one image: `market` (the only writer) and `dashboard` (read-only). They
share one volume with the SQLite database. Both run without root rights, on a read-only file system, with a health
check, a restart policy and JSON logs of limited size. The port is open on 127.0.0.1 only. Without Docker the same two
commands run directly. See OPERATIONS.md.
