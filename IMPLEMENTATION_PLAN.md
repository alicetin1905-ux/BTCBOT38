# IMPLEMENTATION PLAN — authoritative progress record

Statuses: NOT_STARTED · IN_PROGRESS · BLOCKED · IMPLEMENTED · TESTED · VERIFIED · COMPLETE.
A phase is COMPLETE only when **all** its acceptance criteria pass.
At the start of every session, re-verify this file against the repository. Do not trust
earlier claims.

## Phase overview

| # | Phase | Status | Notes |
|---:|---|---|---|
| 1 | Repository audit and system architecture | **COMPLETE** | 2026-12-21. See below |
| 2 | Market data engine | **COMPLETE** | 2026-12-21. All 7 criteria pass. User accepted archive + WS operation without live REST (D-028) |
| 3 | Quant analysis and market structure | **COMPLETE** | 2026-12-21. All 8 criteria pass, incl. lookahead truncation on 60 days of real BTCUSDT |
| 4 | BTC market influence engine | NOT_STARTED | Needs a BTC dominance source decision |
| 5 | Microstructure and liquidity intelligence | NOT_STARTED | |
| 6 | News and event intelligence | NOT_STARTED | Needs source/licensing decisions |
| 7 | AI trading committee | NOT_STARTED | Needs AI provider decision + credential |
| 8 | Strategy engine and tournament | NOT_STARTED | |
| 9 | Risk, portfolio, account, paper execution, state machine | NOT_STARTED | Contracts and transition table already exist |
| 10 | Backtesting and statistical validation | NOT_STARTED | |
| 11 | Trade memory, supervisor, challenger | NOT_STARTED | |
| 12 | Dashboard, reporting, operations | NOT_STARTED | |
| 13 | Integration and certification | NOT_STARTED | |

Phase order deviation (documented): the **Trade Supervisor** is placed in Phase 11 as the
spec says. Until Phase 11 exists, the pipeline runs without a supervisor step, so the Risk
Engine is the last gate. That is safe because the supervisor can only *reduce* risk.

---

## Phase 1 — Repository audit and system architecture — COMPLETE

### Audit findings
- Remote `alicetin1905-ux/BTCBOT38`: created 2026-12-21T13:50Z, size 0, **no branches,
  no commits, no files**. Local branch `claude/gifted-keller-4e9xfx` also had no commits.
- So there was **no existing functionality, frontend, database, config, tests or
  deployment** to inventory or preserve. The functional inventory is empty by fact, not
  by omission.
- Environment: Python 3.12.3 and 3.13.18, uv, Node 22, Docker CLI present.
- External data reachability (measured, see ARCHITECTURE.md §9): Bybit public WS **OK**;
  Bybit REST **blocked (403 geo)**; Bybit public archives **OK**.

### Functional inventory
| Component | Purpose | Health | Tests | Reuse |
|---|---|---|---|---|
| *(none existed)* | — | — | — | — |

Components created in Phase 1:
| Component | Purpose | Health | Tests |
|---|---|---|---|
| `core.time` | UTC and Brussels calendar primitives | Working | 10 |
| `contracts.*` | 25 public contracts + transition table | Working | 63 |
| `config` | Central config: load, validate, fingerprint | Working | 25 |
| `api` | FastAPI `/health`, `/api/v1/config` | Working, runtime-verified | 4 |
| Architecture guard | Layering, no cycles, AI isolation | Working | 5 |
| Paper-only guard | No live-trading code or config | Working | 13 |

### Deliverables
| Deliverable | Location |
|---|---|
| Repository audit + inventory | this section |
| Architecture diagram | ARCHITECTURE.md §3 (Mermaid) |
| Module dependency map | ARCHITECTURE.md §4 + `tests/test_architecture.py` |
| Data contracts | `src/btcbot/contracts/`, DATA_DICTIONARY.md |
| Database design | ARCHITECTURE.md §10 (design only, built in Phase 2+) |
| API design | API_DOCUMENTATION.md |
| Roadmap | this file |
| Baseline test report | TEST_REPORT.md |

### Acceptance criteria
| Criterion | Result |
|---|---|
| Existing functionality documented | PASS (repository was empty; recorded with evidence) |
| Architecture clear | PASS (ARCHITECTURE.md) |
| No circular dependencies | PASS (`test_import_graph_is_acyclic`, `test_layering_is_respected`) |
| Contracts defined and validated | PASS (all 24 required + supporting; 63 contract tests) |
| Application starts | PASS (uvicorn run; `/health` and `/api/v1/config` checked with curl; refuses to start with live-mode config) |
| Baseline tests pass | PASS (120/120 on Py 3.12 and 3.13; ruff clean; mypy --strict clean) |

---

## Phase 2 — Market data engine

### Analysis findings (step A, 2026-12-21)
- Existing code: contracts and config only. No data code exists.
- Bybit v5 response formats were verified against the official docs source
  (`github.com/bybit-exchange/docs`, `docs/v5/...mdx`). Notable points:
  - kline lists are newest-first, and the last bar may be unconfirmed;
  - `minNotionalValue` is undocumented, so `Instrument.min_notional` becomes optional;
  - **HTTP 403 means geo-block or IP ban**, so it is never retried;
  - IP limit: 600 requests per 5 s;
  - order-book `u=1` means the service restarted, so the local book must be reset.
- Archive: daily trade files are 14–90 MB compressed (BTCUSDT ≈ 30 GB/year), so they are
  streamed and aggregated, never stored raw. The MT4 kline archive ends 2024-11; it is used
  only to **cross-check** our trade aggregation.

### Files
| Create | Purpose |
|---|---|
| `storage/db.py`, `storage/migrations/0001_market_data.sql` | SQLite (WAL) connection and migration runner |
| `storage/market_repo.py` | Store candles (confirmed only; duplicates detected; conflicting revisions recorded and never overwritten), instruments, funding, OI, long/short ratio, data-quality events |
| `data/bybit_parse.py` | Bybit REST/WS/archive payloads → contracts (single normalisation point) |
| `data/rest_client.py` | Async public REST client: rate limiter, bounded retries with backoff, retCode handling, 403 classification |
| `data/ws_client.py` | Public WS: subscribe in batches, ping every 20 s, receive timeout → reconnect with backoff, resubscribe |
| `data/archive.py` | Stream public.bybit.com trade dumps → 5M candles → higher timeframes |
| `data/quality.py` | Series checks (gap, duplicate, out-of-order, misaligned), stream-order guard, freshness monitor |
| `data/ticker_state.py` | Merge ticker snapshot and delta messages |
| `data/ingest.py` | Validate, store and record quality events; REST/archive backfill; gap recovery; instrument discovery |
| `data/live.py`, `data/__main__.py` | Live service and CLI (`probe`, `discover`, `backfill-archive`, `backfill-rest`, `live`, `quality`) |
| `scripts/verify_archive_vs_mt4.py` | Cross-check of the production archive path against Bybit's MT4 kline export (added during verification) |
| Modify | `contracts/market.py` (DataQualityEvent, LongShortRatio, optional min_notional), `config` (`[data]` section) |

Out of scope (Phase 5): local order-book maintenance, sequence-gap recovery and depth
metrics. Phase 2 only parses and validates order-book and trade messages.

### Acceptance criteria
| Criterion | How it is verified |
|---|---|
| Live market updates work | Live WS run for real symbols: tickers, klines, order book, trades parsed into contracts |
| Historical candles retrievable | Archive backfill of real days into SQLite; cross-checked against MT4 exchange candles; REST kline path tested on documented formats |
| WebSocket recovery works | Forced disconnect in a live run → reconnect + resubscribe; unit tests with fake socket |
| Duplicate data prevented | Re-ingest the same data → 0 new rows; unique keys; conflicting revisions not overwritten |
| Candle alignment correct | Contract grid check + aggregation tests + MT4 cross-check |
| Stale data detected | Freshness monitor unit tests + live run with an artificially short threshold |
| Timestamp handling validated | ms→UTC parsing tests; unconfirmed bars excluded; archive day boundaries in UTC |

Note: live REST verification is **BLOCKED in this environment** (geo-block). REST code is
tested against the documented formats and must be run live on a host where REST works
before the REST criteria count as VERIFIED.

### Status per acceptance criterion (2026-12-21; evidence in TEST_REPORT.md)
| Criterion | Status | Evidence |
|---|---|---|
| Live market updates work | **VERIFIED** | 150 s live run, 3 symbols, 4 stream kinds: 29,411 messages, 0 parse errors, 0 out-of-order; confirmed bars stored at the 5M boundary |
| Historical candles retrievable | **VERIFIED (archive)**; REST path TESTED only | 9-day backfill: all 6 timeframes complete, 0 gaps; archive path = Bybit klines exactly (65/65 live bars; 72/72 MT4 hours, 3 symbols). REST klines: documented-format tests; live run BLOCKED |
| WebSocket recovery works | **VERIFIED** | forced disconnect → reconnect + resubscribe; 6 forced disconnects in 100 s → 6 reconnects, 0 errors; frozen connection → stale detected → reconnect ≈ 6 s after the receive timeout |
| Duplicate data prevented | **VERIFIED** | re-run: 0 inserted / 828 duplicates; differing revisions → 223 conflicts, originals kept |
| Candle alignment correct | **VERIFIED** | contract grid check; complete-window resampling; daily = 5M-derived; MT4 hours match with documented UTC+3 offset |
| Stale data detected | **VERIFIED** | live frozen-connection run: entries blocked at 30.1 s (10 s book limit), CRITICAL STALE events, recovery at 56.6 s |
| Timestamp handling validated | **VERIFIED** | ms→UTC tests; confirmation by server time; archive UTC day bounds; ms parsing without float |

REST-only deliverables, implemented and **TESTED against Bybit's official examples, live
verification BLOCKED here**: instrument discovery and metadata change detection, REST kline
backfill, funding / OI / long-short history, REST gap recovery, server-time skew in `probe`.

**Decision (2026-12-21, D-028):** the user accepted archive + WS operation. Phase 2 is
therefore **COMPLETE**. The REST-only deliverables above stay in the code, tested against
documented formats. They are **unavailable** in operation unless the system runs where
Bybit REST is reachable, and must be verified live there before being relied on. Instrument
specifications, needed by the Phase 9 Risk Engine, are an open dependency (D-029).

Verification found and fixed eight defects before commit (TEST_REPORT.md "Defects found"),
the most important being the archive candle convention (D-019).

Deviation from the original roadmap: the 365-day BTCUSDT backfill was replaced by a 9-day
continuous backfill plus exact cross-checks (D-027). The "minimal watchdog freshness signal"
is `LiveMarketData.entries_allowed()`; there is no `watchdog` package yet.

## Phase 3 — Quant analysis and market structure — COMPLETE

The final rules are in DATA_DICTIONARY.md ("Analysis rules"); decisions D-030 to D-035.
The plan below is kept as written, with corrections marked.

### Analysis findings (step A, 2026-12-21)
- Spec: §35 (tasks and acceptance tests), §6 (indicators incl. candle body/range and volume
  acceleration; trend continuation/exhaustion; daily and intraday highs/lows), §7 (SMC incl.
  buy/sell-side liquidity, stop runs, liquidity pools; every structure has level/zone,
  detection time, timeframe, directional context, confirmation status, invalidation and
  current validity; explicit mathematical rules only), §12 (regime classifier; the roadmap
  places the `regime` package in Phase 3).
- Inputs: confirmed candles from storage (archive and WS; REST unavailable, D-028).
- Existing contracts cover swings, BOS/CHoCH, SMC zones and regimes, but `StructureEvent`
  has no invalidation fields, and support/resistance, consolidation and breakouts have no
  contract.

### Design
- **numpy only** (no pandas) for indicator arrays (float64). Prices in structures stay
  `Decimal`, taken from the candles themselves, so levels are exact.
- **Gaps:** a series is split into contiguous segments at missing candles. Each segment is
  analysed on its own: warm-up restarts after a gap and nothing is carried across it
  (fail-closed; no interpolation).
- **No lookahead, by construction and by test.** Every output at bar *t* depends only on
  bars ≤ *t*. Structures are event-sourced: `detected_at` (close of the bar that confirmed
  it) and `invalidated_at` (close of the bar that invalidated it). `as_of(t)` gives the
  state at time *t*. The core test: analysing the first *k* bars gives exactly the full
  analysis viewed as of bar *k*, for every *k*.
- Undefined values (warm-up, 0/0) are `NaN` and mean "no signal". They are never filled.

### Rules (parameters in config `[quant]` / `[regime]`; initial values are unvalidated)
| Item | Rule |
|---|---|
| SMA / EMA | SMA over n; EMA α = 2/(n+1), seeded with the SMA of the first n values; first value at index n−1 |
| RSI | Wilder smoothing over n; first value at index n. No movement at all (gain = loss = 0) → 50; loss = 0 → 100 |
| MACD | EMA12 − EMA26; signal = EMA9 of MACD; histogram = MACD − signal |
| ATR | Wilder over n of true range (first TR = high − low); first value at index n−1 |
| Bollinger | SMA20 ± 2 × population std; bandwidth = (upper − lower)/middle; %b undefined when width is 0 |
| VWAP | Exact, from Bybit turnover: Σ turnover / Σ volume since 00:00 UTC; undefined until volume > 0 |
| Relative volume | volume / mean volume of the previous n bars (current bar excluded) |
| Momentum | close / close n bars ago − 1 |
| Volatility | sample std of log returns over n (not annualised) |
| Body / range | abs(close − open) / (high − low); undefined for a zero range |
| Volume acceleration | mean volume of the last n bars / mean volume of the n bars before − 1 |
| Swing high / low | Pivot at i: high[i] > every high of the L bars before and ≥ every high of the R bars after (lows mirrored). Confirmed at the close of bar i+R; the window must be contiguous |
| HH / HL / LH / LL / EQH / EQL | Compared with the previous confirmed swing of the same kind; within the equal tolerance (k × ATR at confirmation) → EQH / EQL |
| BOS / CHoCH | A **close** beyond the latest unbroken confirmed swing level. In the direction of the current trend (or with no trend yet) → BOS; against it → CHoCH (trend flips). Each level breaks once. Invalidation level = the opposite protected swing; a close beyond it invalidates the event |
| Exhaustion | A new HH whose RSI at the pivot is ≥ d points below the RSI at the previous HH (bearish divergence); LL mirrored |
| Support / resistance | Clusters of ≥ 2 confirmed swing prices within the tolerance. Zone = [min, max]; detected when the 2nd touch is confirmed; invalidated by a close beyond the zone by > tolerance |
| Consolidation | The last n bars have a total range ≤ k × ATR. Box = that range; invalidated by a close outside the box |
| Breakout / breakdown | A close above a resistance zone, consolidation box or previous UTC day high (mirrored). Invalidated by a close back inside (failed breakout) |
| Daily / intraday high & low | Previous UTC day high/low (known at 00:00 UTC; invalidated when taken out); running high/low of the current UTC day |
| Equal highs / lows; pools | ≥ 2 confirmed swing highs (lows) within the tolerance with no higher high (lower low) between them; ≥ 3 → liquidity pool. Invalidated when price trades through the zone |
| Buy-side / sell-side liquidity | Each unswept confirmed swing high / low. Invalidated when traded through |
| Liquidity sweep (= stop run) | A bar trades beyond an active liquidity level but **closes back** on the original side. Zone = [level, extreme]; invalidated by a close beyond the extreme |
| Displacement | Range ≥ k × ATR (of the previous bar) and body/range ≥ b. Invalidated when a close fully retraces it (beyond its open) |
| FVG | Bullish: low[i] > high[i−2], gap ≥ m × ATR; zone [high[i−2], low[i]]; detected at the close of bar i; invalidated by a close below the zone (bearish mirrored) |
| Order block | On a bullish BOS/CHoCH at bar b: the last bearish candle j within the lookback before b, with a bullish displacement in (j, b]. Zone = candle j's range; invalidated by a close below it (bearish mirrored). Nothing found → no order block |
| Premium / discount | Dealing range = latest confirmed swing high and low (high > low). Equilibrium = midpoint; premium above, discount below. Invalidated when a close leaves the range |
| Regime | Trend: BULL if structure bias is bullish **and** close > EMA50 **and** EMA20 > EMA50 **and** momentum > 0 (BEAR mirrored), else RANGE. Volatility: ATR% percentile → HIGH / LOW; Bollinger bandwidth ratio → EXPANSION / CONTRACTION. Recent exhaustion → TREND_EXHAUSTION. BTC conditions (Phase 4) and EVENT_DRIVEN (Phase 6) are added later. Not enough warm-up → no regime |

### Files
| Create | Purpose |
|---|---|
| `quant/series.py` | `Bars` (columnar view of confirmed candles), split into contiguous segments |
| `quant/indicators.py` | Indicators above (pure numpy functions) |
| `quant/structure.py` | Swings, labels, BOS/CHoCH, exhaustion, S/R, consolidation, breakouts, daily/intraday H/L |
| `quant/smc.py` | Equal H/L, pools, BSL/SSL, sweeps, displacement, FVG, order blocks, premium/discount |
| `quant/analysis.py` | One entry point per segment; `as_of(t)` views |
| `regime/classifier.py` | Regime classifier |
| `regime/__main__.py` | CLI over stored candles (`analyse`, `verify`). *Correction:* planned as `quant/__main__.py`; moved because it imports `regime` (D-035) |
| Modify | `contracts/analysis.py` (zone base with `as_of`, `StructureZone`, event invalidation, `EXHAUSTION`, `DISPLACEMENT`), config `[quant]` / `[regime]` |

### Acceptance criteria (§35)
| Criterion | Verification |
|---|---|
| Indicator warm-up periods | Exact count of leading NaN per indicator and parameter |
| Missing candles | A gap splits the series; results equal per-segment analysis; nothing carried across |
| Flat prices | Defined values (RSI 50, ATR 0, volatility 0), undefined → NaN; no swings / FVG / displacement |
| Zero volume | VWAP / relative volume / volume acceleration undefined, never ∞ |
| Volatility spikes | Finite outputs; ATR and regime react; displacement detected |
| Boundary conditions | Empty input, length < n, n = 1, invalid parameters rejected |
| Swing confirmation | A swing appears only after R closed bars, with the correct `confirmed_at` |
| Lookahead prevention | Truncation test for every indicator and structure, on random walks and real BTCUSDT candles |
| Deterministic, independently testable | Indicators checked against separate plain-Python reference implementations; repeated runs identical |

### Status per acceptance criterion (2026-12-21; evidence in TEST_REPORT.md)
| Criterion | Status | Evidence |
|---|---|---|
| Indicator warm-up periods | **VERIFIED** | Exact leading-NaN counts for 13 indicators; regime warm-up 113 bars (tested, and measured on real 4H) |
| Missing candles | **VERIFIED** | Synthetic gap: second segment equals a standalone analysis; real data with 16 deleted 5M bars: 0 structures survive a gap; warm-up restarts |
| Flat prices | **VERIFIED** | RSI 50, ATR 0, volatility 0, %b/body ratio undefined; no swings, events, FVG, displacement, sweeps or order blocks; regime RANGE without volatility labels |
| Zero volume | **VERIFIED** | VWAP, relative volume and volume acceleration undefined (NaN), never ∞; VWAP resumes on the first bar with volume |
| Boundary conditions | **VERIFIED** | Empty input, length < n, n = 1, invalid periods and NaN input rejected; series with mixed symbols, unconfirmed or unsorted candles rejected; invalid config rejected |
| Swing confirmation | **VERIFIED** | A swing appears only at the close of bar i+R, with exact `confirmed_at`; swings equal a brute-force search for 3 parameter sets |
| Lookahead prevention | **VERIFIED** | Truncation test: synthetic (26 cut-offs + dense on 3 walks) and **real BTCUSDT, 6 timeframes, ~60 cut-offs each, plus gapped real data: 0 mismatches**. Covers indicators, structures, SMC, `MarketStructure` and regime |
| Deterministic, independently testable | **VERIFIED** | Plain-Python references agree on synthetic and real data; brute-force checks for swings, FVG and displacement; repeated runs identical; 304 tests on Py 3.13 and 3.12 |

## Roadmap for Phases 2–13

Each phase follows the §46 workflow: analyse → plan → implement → test → verify →
document → checkpoint → report.

**Phase 2 — Market data engine.** Implemented; see the Phase 2 section above.

**Phase 3 — Quant.** Pure functions over numpy (D-030) with documented warm-up periods.
Swings confirmed by N right-hand bars, with `confirmed_at` set. BOS/CHoCH, equal
highs/lows (tolerance in ATR units), sweeps, OB, FVG, displacement, premium/discount.
Regime classifier. Property tests check that truncating future data never changes past
outputs (lookahead test).

**Phase 4 — BTC influence.** Phase 5 — Microstructure. Phase 6 — Events. As specified;
each produces its contract from §5.

**Phase 7 — Committee.** Provider abstraction, five prompts (versioned), independent
round, debate round, scoring per config weights, veto, persistence. Deterministic tests
use a recorded fake provider. Live AI calls only after a provider decision.

**Phase 8 — Strategies A–D + tournament registry.** **Phase 9 — Money**: account ledger,
risk engine (sizing per RISK_SPECIFICATION.md), state machine, paper execution,
persistence and restart recovery. **Phase 10 — Backtester** reusing Phase 9 code.
**Phase 11 — Memory, supervisor, challenger.** **Phase 12 — Dashboard and reports.**
**Phase 13 — Certification.**

## Risks and dependencies

| Risk / dependency | Impact | Mitigation / decision needed |
|---|---|---|
| Bybit REST geo-blocked from this cloud env | Instrument metadata, funding/OI/long-short history and REST gap recovery unavailable | **Decided (D-028):** run on archive + WS. Re-check with `probe` on any new host |
| Instrument specifications (qty step, tick size, limits) are REST-only | The Phase 9 Risk Engine cannot size orders without them | **Decision needed before Phase 9 (D-029)**; never guessed |
| Archive bandwidth | ≈ 30 GB and ≈ 1.5 h per BTCUSDT year | Backfill on the deployment host; size the history before Phase 10 |
| Funding/OI history REST-only | Backtests may lack funding costs | Mark as a data limitation; never estimate |
| Historical order books only from 2023-01-18 and are large | Microstructure backtests limited | Ablation compares with/without; report coverage |
| BTC dominance source | Phase 4 | Choose a reliable public source (decision later) |
| News sources and terms of use | Phase 6 | Official calendars/RSS; respect terms |
| AI provider and cost | Phase 7 | Decision + credential needed before Phase 7 |
| Margin cap vs risk % interaction | Actual risk is usually well below 5% | Documented in RISK_SPECIFICATION.md §3; **user confirmed intended** (D-013) |

## Session log

### Session 1 — 2026-12-21
- **Current phase:** Phase 1 → COMPLETE.
- **Completed:** audit; architecture; contracts; config manager; minimal API; architecture
  and paper-only guard tests; all documentation.
- **Tests:** `uv run pytest` 120 passed (Py 3.13 and 3.12); `ruff check` clean;
  `ruff format --check` clean; `mypy --strict` clean; runtime check of API via uvicorn + curl.
- **Blockers:** none for Phase 1. Phase 2 live REST verification depends on the user's
  answer about the deployment host.
- **Exact next action:** get the user's answer on the REST/host question and approval of
  this architecture, then start Phase 2 step A (analyse) by writing the Phase 2 plan
  section of this file: files, interfaces, tests, acceptance criteria.

### Session 2 — 2026-12-21
- **Current phase:** Phase 2 → VERIFIED except the REST paths (BLOCKED here). Not COMPLETE.
- **Completed:** storage layer and migration 0001; Bybit parsers; REST client; WS client;
  archive candles and resampling; quality checks; ingest and live services; CLI; MT4
  cross-check script; live verification; all documents updated.
- **Tests:** 215 passed (Py 3.13 and 3.12); ruff, format, mypy --strict clean. Live: WS run
  with forced reconnect, frozen-connection staleness run, 9-day archive backfill,
  idempotency, revision protection, two independent exact cross-checks against Bybit klines.
- **Blockers:** REST live verification (geo-block). User decisions pending: deployment host /
  REST access; awareness of the margin-cap effect (D-013).
- **Exact next action:** get the user's decision on REST. If a REST-capable host is
  available, run `uv run python -m btcbot.data probe`, then `discover`, then
  `backfill-rest --symbol BTCUSDT --timeframe 60 --days 3`. Compare the REST bars with the
  archive bars for the same hours (they should match exactly per D-019) and record the
  results in TEST_REPORT.md. Then mark Phase 2 COMPLETE and start Phase 3 step A. If the
  user accepts archive + WS only, record that decision and start Phase 3 step A.

### Session 2 (continued) — user decisions
- **User decisions (2026-12-21):** (1) accept archive + WS operation without live REST
  verification (D-028); (2) the margin-cap effect is intended (D-013).
- **Current phase:** Phase 2 → **COMPLETE**. Phase 3 → NOT_STARTED.
- **Open dependency:** instrument specifications for Phase 9 (D-029).
- **Exact next action:** when the user says to start Phase 3, do step A (analyse). Re-read
  the docs, re-verify the repository (215 tests), then write the "Phase 3 — plan" section
  of this file: indicators and warm-up periods, swing confirmation, BOS/CHoCH, liquidity
  zones, regime classifier, the truncation lookahead test, files, interfaces and acceptance
  criteria. Inputs are stored candles (`MarketRepository.get_candles`) from archive and WS.

### Session 3 — 2026-12-21 (Phase 3)
- **Current phase:** Phase 3 → **COMPLETE** (all 8 criteria VERIFIED).
- **Completed:** plan (step B); contracts (zone lifecycle with `as_of`, `StructureZone`,
  event invalidation); config `[quant]` / `[regime]`; `quant.series`, `quant.indicators`,
  `quant.structure`, `quant.smc`, `quant.analysis`, `regime.classifier`, analysis CLI;
  60-day real-data verification; all documents updated; version 0.3.0.
- **Tests:** 304 passed (Py 3.13 ×3, Py 3.12 ×3); ruff, format, mypy --strict clean.
  Real data: truncation on 6 timeframes and on gapped copies, 0 mismatches.
- **Defects fixed:** quadratic runtime, a closure bug, flat-market volatility label, a
  layering violation (TEST_REPORT.md).
- **Blockers:** none for Phase 3. Open for later phases: D-008 (AI provider, Phase 7),
  D-029 (instrument specs, Phase 9). Phase 4 needs a BTC dominance source decision.
- **Exact next action:** when the user says to continue, start Phase 4 step A (BTC market
  influence): re-read the spec sections on BTC influence, re-verify the repository
  (304 tests), and write the "Phase 4 — plan" section. Open question to put to the user in
  that plan: the BTC dominance source (no Bybit endpoint provides it; options must be
  public and documented, never estimated).
