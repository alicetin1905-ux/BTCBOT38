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
| 4 | BTC market influence engine | **COMPLETE** | 2026-12-21. All 7 criteria pass. BTC dominance not integrated: no reliable free source with history (D-036, open) |
| 5 | Microstructure and liquidity intelligence | **COMPLETE** | 2026-12-21. All 8 criteria pass, incl. live verification. Nothing consumes it before Phase 8 |
| 6 | News and event intelligence | **COMPLETE** | 2026-12-21. All 8 criteria pass, incl. live verification. Official sources only, by user choice (D-048): no exchange announcements and no crypto news |
| 7 | AI trading committee | **COMPLETE** | 2026-12-22. All 8 criteria pass with scripted answers. The real model answered all four rounds and one supervisor review, every answer usable (D-136) |
| 8 | Strategy engine and tournament | **COMPLETE** | 2026-12-21. All 7 criteria pass. No strategy is validated or approved. Started at the user's request while the live check of Phase 7 is open |
| 9 | Risk, portfolio, account, paper execution, state machine | **COMPLETE** | 2026-12-21. All 11 criteria pass in tests with made-up contract specifications. Without real ones (D-029) every proposal is refused |
| 10 | Backtesting and statistical validation | **COMPLETE** | 2026-12-22. All 10 criteria pass. The result is negative: no strategy passed; two are rejected, two have too few trades |
| 11 | Trade memory, supervisor, challenger | **COMPLETE** | 2026-12-22. All 8 criteria pass. The supervisor's model was tested with scripted answers only, like the committee (Phase 7) |
| 12 | Dashboard, reporting, operations | **COMPLETE** | 2026-12-22. All 8 criteria pass. The trading loop followed in Phase 13 |
| 13 | Integration and certification | **COMPLETE** | 2026-12-22. Complete chain, ten faults, risk audit and historical process. No strategy approved, no paper trade on live data. See CERTIFICATION_REPORT.md |

## Saved for later: actions on the owner's computer

Postponed by the owner on 2026-12-21. Both run in the same folder, possible from 2026-12-22.

| # | Action | Needed for | What to share |
|---:|---|---|---|
| 1 | OPERATIONS.md, "Check with the real model" (`tests.real_model`) | Phase 7 → COMPLETE | **Done 2026-12-22:** PASSED |
| 2 | `probe` and `discover` | D-029 | **Done 2026-12-22:** REST answers there, 842 specifications stored |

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

## Phase 4 — BTC market influence engine — COMPLETE

Decisions D-036 to D-040. The plan is kept as written.

### Analysis findings (step A, 2026-12-21)
- Spec: §14 (BTC analysis: 4H/1H structure, 15M momentum, daily H/L, S/R, BOS/CHoCH,
  volatility, relative volume, liquidity, shocks; cross-market: dominance, ETH/BTC, alt vs
  BTC, sector strength, correlation, relative volume / momentum / volatility; shock
  detection; influence score 0–100), §36 (tasks and acceptance tests).
- Phase 3 already provides everything needed for BTC itself: `analyse(...).as_of(t)` on
  BTCUSDT 4H / 1H / 15M / 5M, plus the regime classifier.
- Contract `BTCInfluenceAssessment` exists. It lacks the numeric evidence, a rejection flag
  and a list of inputs that were unavailable.
- **Inputs not available, so they are reported as unavailable and never estimated:**
  - **BTC dominance.** No Bybit endpoint provides it. CoinGecko's free `/global` endpoint is
    reachable from here (it returned 52.95% on 2026-12-21), but its history needs a paid key
    (HTTP 401). Live-only, it could never be backtested or validated, and using it means
    allowing a non-Bybit host. **User decision: D-036.**
  - **Sector strength.** Needs a sector taxonomy; none from Bybit.
  - **Liquidations and liquidity deterioration** (shock inputs). Need the order book and
    liquidation streams, which belong to Phase 5.
- **Integration** with the committee, strategies, Risk Engine, supervisor and dashboard
  happens in those phases (7, 8, 9, 11, 12). Phase 4 delivers the contract they consume.

### Design
- **ETH/BTC** is the synthetic cross `ETHUSDT close / BTCUSDT close` on synchronised bars.
  The USDT leg cancels. It is labelled synthetic: Bybit linear has no ETHBTC perpetual.
- **Synchronisation:** two series are joined on identical `open_time` (confirmed bars only).
  A return counts only if **both** series have the bar and the bar before it (no return
  spans a gap in either series). Windows are bounded in time, not in bar count, so a gap
  shrinks the sample instead of reaching further back.
- **Point-in-time:** the assessment at *t* uses only bars closed by *t* (Phase 3 `as_of`).
  Truncation test as in Phase 3.
- **Fail-closed:** missing, stale or unwarmed BTC data → `UNAVAILABLE` (score None), which
  **requires additional confirmation**.
- **The score uses only the specified BTC inputs.** Cross-market metrics (relative
  strength, ETH/BTC, relative volume and volatility) are reported as features with
  reasons, but do not move the score until they are validated (Rule 4).

### Rules (parameters in config `[btc_influence]`; initial values unvalidated)
| Item | Rule |
|---|---|
| BTC bias ∈ [−1, 1] | Weighted mean of: 4H structure trend (+1/−1/0), 4H regime (BULL +1, BEAR −1, RANGE 0), 1H structure trend, 15M momentum z = clip(ln(1+momentum) / (volatility × √n) / 2, −1, 1). Weights in config |
| Alignment | d × bias, with d = +1 for LONG, −1 for SHORT |
| Coupling | Target BTCUSDT: 1. Else correlation ρ of synchronised 1H log returns over the last `correlation_hours`, needing ≥ `min_correlation_samples`: coupling = clip(ρ, 0, 1). **ρ unknown:** coupling 1 if alignment < 0 (opposition counts fully), 0 if alignment ≥ 0 (support does not count). Fail-safe in both directions |
| Score | 50 + 50 × alignment × coupling, in [0, 100]. 50 = neutral |
| Stance | UNAVAILABLE if inputs are missing. HIGH_RISK if a shock is active. Else SUPPORTIVE ≥ `supportive_at`, OPPOSING ≤ `opposing_at`, else NEUTRAL |
| Additional confirmation | Required for OPPOSING, HIGH_RISK, UNAVAILABLE, or any active shock |
| Rejection recommended | Score ≤ `reject_at`, or an active shock moving against the direction |
| Shock (BTC 5M) | Rapid move: \|ln(close_i / close_{i−k})\| ≥ z × σ₁ × √k, with σ₁ = std of 1-bar log returns over the previous `shock_lookback` bars. Supporting factors: relative volume ≥ v; ATR now / ATR m bars ago ≥ e; a 1H CHoCH in the last h hours. **Shock = rapid move, or ≥ 2 supporting factors.** Stays active for `shock_cooldown_bars`. Direction = sign of the k-bar move |
| BTC data present | Last closed BTC bar on 5M / 15M / 1H / 4H is the most recent one possible at *t* (not stale); 4H regime and shock statistics defined |
| Correlation, beta | Pearson ρ and β = cov / var(BTC) on synchronised returns; undefined for zero variance |
| Relative strength | Alt return − BTC return over n synchronised 1H bars (same start and end times) |
| Relative volume / volatility | Alt / BTC on 1H (relative volume 20, volatility 20) |
| ETH/BTC | Change over n bars and trend sign (EMA fast vs slow) of the synthetic ratio |

### Files
| Create | Purpose |
|---|---|
| `btc_influence/sync.py` | Synchronised closes and returns of two series up to *t* |
| `btc_influence/relative.py` | Correlation, beta, relative strength / volume / volatility, ETH/BTC |
| `btc_influence/shock.py` | BTC shock detection |
| `btc_influence/engine.py` | BTC context per *t*, influence score, `BTCInfluenceAssessment` |
| `btc_influence/__main__.py` | CLI: `assess`, `shocks`, `verify` over stored candles |
| Modify | `contracts/analysis.py` (`features`, `reject_recommended`, `unavailable_inputs`; UNAVAILABLE ⇒ confirmation), config `[btc_influence]` |

### Acceptance criteria (§36)
| Criterion | Verification |
|---|---|
| Synchronised market data | Join on open_time; returns never span a gap in either series; time-bounded windows; tests with bars missing in one series and different start times |
| Relative strength calculations | Against plain-Python references on synthetic and real data |
| Correlation sample requirements | Below the minimum → no correlation, sample size reported, fail-safe coupling; zero variance → undefined; perfectly (anti-)correlated synthetic series → ±1 |
| Missing BTC data | No BTC, stale BTC, gap / warm-up → UNAVAILABLE, score None, confirmation required |
| Shock detection | Synthetic spikes trigger; calm data does not; cooldown; direction; real 60-day BTC scan reported |
| Additional confirmation requirements | Every stance / shock combination checked against the rules; contract validators |
| Risk Engine independence | Layering test (btc_influence cannot import account / risk / state / execution); the contract has no size, leverage or approval field; the score cannot approve |
| (Phase 3 standard) No lookahead | Truncation test of the assessment on synthetic and real data |

### Status per acceptance criterion (2026-12-21; evidence in TEST_REPORT.md)
| Criterion | Status |
|---|---|
| Synchronised market data | **VERIFIED** (synthetic gaps; real data vs raw database rows) |
| Relative strength calculations | **VERIFIED** (manual values; exact on real ETH and SOL) |
| Correlation sample requirements | **VERIFIED** |
| Missing BTC data | **VERIFIED** (missing, stale, unwarmed, gap) |
| Shock detection | **VERIFIED** for price, volume, volatility and structure. Liquidations and liquidity deterioration: Phase 5 |
| Additional confirmation requirements | **VERIFIED** (all stances; contract-enforced) |
| Risk Engine independence | **VERIFIED** structurally (imports, contract fields). To be re-tested against the real Risk Engine in Phase 9 |

| §36 task not done here | Why |
|---|---|
| BTC dominance | "Where reliable": no free source with history (D-036) |
| Integration with committee, strategies, Risk Engine, supervisor, dashboard | They do not exist yet; each integrates in its own phase |

## Phase 5 — Microstructure and liquidity intelligence — COMPLETE

Decisions D-041 to D-047. The rules below were updated where verification changed them
(D-043, D-044, D-046).

### Analysis findings (step A, 2026-12-21)
- Spec: §13 (order book, trade flow, walls, execution quality, breakout confirmation,
  score 0–100, five states) and §37 (tasks and acceptance tests). Also the two BTC shock
  inputs deferred by D-039.
- **Measured on the live public stream (55 s, 6,253 book messages):** the update id `u`
  always increases by exactly 1 per topic and `seq` never decreases; no delta deleted an
  unknown level; the level count stayed equal to the subscribed depth. The Bybit docs do not
  promise the +1 step. Violations of any of these therefore mean "resubscribe".
- **Depths:** 50, 200 and 1000 are accepted; 500 is rejected. On BTCUSDT 50 levels cover
  about ±1 bps of price and 200 levels about ±6 bps, so walls and depth use 200.
- **`allLiquidation.{symbol}`** exists. `S` is the side of the liquidated *position* and `p`
  the bankruptcy price (docs, and a recorded message). The stream is silent when nobody is
  liquidated, so silence cannot be used as a health signal.
- **Not visible in public data:** RPI orders (excluded from the book by Bybit), hidden
  orders, who owns an order, and whether a shrinking level was cancelled or traded (trades
  at that price are the only evidence).
- **History:** order books exist only where they were recorded. They are never rebuilt from
  candles. Bybit publishes recorded books for download; that source is not used in this phase.

### Design
- `data.live` parses and hands events to a `MarketObserver` (protocol in `data`), so the
  lower layer never imports `microstructure`. Every dropped message is reported to the
  observer. When the book loses synchronisation the live service resubscribes.
- One clock: windows use the **arrival time**. The gap to the exchange timestamp is checked
  separately (delayed feed or wrong clock → unavailable).
- **Fail-closed:** not synchronised, stale, delayed or not warmed up → `DATA_UNAVAILABLE`.
  A hole in a stream restarts that stream's windows; nothing continues across it.
- **Recording and replay** use the live code path, so a replayed assessment equals the live
  one. A moment that was not recorded gives `DATA_UNAVAILABLE`.
- `reject_recommended` is measured evidence against trading. `CONFIRMED` is supporting
  evidence. Neither approves, sizes or levers a trade.

### Rules (parameters in config `[microstructure]`; initial values unvalidated)
| Item | Rule |
|---|---|
| Synchronised book | Snapshot, then every delta: `u` = previous + 1, `seq` increasing, deleted levels exist, level count ≤ depth, not crossed, no empty side. First violation → book cleared, resubscribe, wait for a snapshot |
| Spread, depth, imbalance | (ask − bid) / mid; Σ price × size over the top 5 / 10 / 20; (bid − ask) / (bid + ask). Exact decimals |
| Concentration | Largest level / top-20 depth, per side |
| Slippage, impact | Walk the visible book for the size: average fill vs best price; worst price reached vs best price. Total cost = average fill vs mid. Fees excluded |
| Execution adequate | Size fully fillable, and spread, slippage, total cost and share of the depth within the allowed slippage inside their limits. Checked for BUY and SELL: a position must also be closed |
| Trade flow | Aggressor buy / sell USDT, ratio, CVD (long window and session), delta share, acceleration (short rate / earlier rate), trade sizes (median, p90, max, share of large trades), price move per window. Block trades and duplicates excluded |
| Exhaustion | *Absorption:* strong one-sided flow with less than x bps of movement. *Fading:* a strong move whose flow then slows or flips |
| Liquidity changes | USDT added / removed between samples at prices visible in both; share of removals not explained by trades |
| Wall | Level ≥ max(k × median level, share of visible depth) near the mid. Persistent after n s. Gone when 70% of its peak is lost: CONSUMED if trades explain ≥ half, else CANCELLED (rapid if younger than m s). REPLENISHED = refilled at the same price; MIGRATED = similar size at another price |
| Suspicious | Repeated rapid cancellation of walls that did not simply move. Never called proven spoofing |
| Unstable liquidity | Spread ≥ r × its median (and ≥ a floor), or depth near the price < q × its median, on either side. Holds for some seconds → `LIQUIDITY_UNSTABLE`, rejection recommended |
| Pressure | w₁ × mean imbalance + w₂ × short-window delta share; ≥ +p BUY, ≤ −p SELL, else BALANCED |
| Quality score | Mean of spread room, slippage room, depth room and stability, × 100. Direction-neutral |
| Entry confirmation | Nine §13.5 inputs, each 0–1, weighted to 0–100. REJECTED on unstable liquidity or inadequate execution; UNAVAILABLE if any input is missing; not confirmed below the threshold, when the pressure does not lean in the trade direction, or when the setup is not there |
| BTC shock inputs | Unstable BTC book, and a liquidation spike (≥ a floor and ≥ a share of traded volume in the window), each count as a supporting factor at the latest bar. Shock rule unchanged: a rapid move or ≥ 2 supporting factors |

### Files
| Create | Purpose |
|---|---|
| `microstructure/book.py` | Local book, integrity checks |
| `microstructure/metrics.py`, `execution.py` | Spread, depth, imbalance, slippage; execution quality |
| `microstructure/flow.py`, `liquidity.py` | Trade flow; stability, liquidity changes, walls |
| `microstructure/engine.py` | State per symbol, `MicrostructureAssessment`, `LiveStress` |
| `microstructure/confirmation.py` | Breakout and pullback confirmation |
| `microstructure/recording.py`, `__main__.py` | Record / replay; CLI `live`, `replay` |
| Modify | `data/live.py` (observer, tap), `bybit_parse.py` (liquidations), contracts, config, `btc_influence` (live shock inputs) |

### Acceptance criteria (§37)
| Criterion | Verification |
|---|---|
| Order-book synchronisation | Every integrity rule violated once; recorded real messages; book equal to independent topics at the same `seq` |
| Snapshot recovery | Gap → unavailable → resubscribe → new snapshot → usable after warm-up; service reset (`u` = 1); live forced disconnect |
| Spread calculations | Hand-computed values; ticker stream |
| Imbalance calculations | Hand-computed values, bounds |
| CVD calculations | Hand-computed; duplicates, block trades, window edges, holes; real trades against an independent sum |
| Slippage estimates | Hand-computed walks, both sides, partial fills; property: cost never falls with size |
| Missing historical data | Before / after / inside a gap of a recording → `DATA_UNAVAILABLE`; no import path from candles to books |
| Unstable liquidity rejection | Depth collapse and spread blow-out → `LIQUIDITY_UNSTABLE`, rejection, confirmation REJECTED |
| (Phase 3 standard) No lookahead | Assessment at *t* unchanged when later messages are removed; live = replay |

### Status per acceptance criterion (2026-12-21; evidence in TEST_REPORT.md)
| Criterion | Status |
|---|---|
| Order-book synchronisation | **VERIFIED** (live, against independent topics) |
| Snapshot recovery | **VERIFIED** (live forced disconnect; gaps by removing real messages) |
| Spread calculations | **VERIFIED** (by hand; independent recomputation on real data) |
| Imbalance calculations | **VERIFIED** (as above) |
| CVD calculations | **VERIFIED** (as above) |
| Slippage estimates | **VERIFIED** as calculation. Not comparable with real fills: paper only |
| Missing historical data | **VERIFIED** |
| Unstable liquidity rejection | **VERIFIED** (synthetic; also occurred on real data) |

| Task not done here | Why |
|---|---|
| Use by strategies and Risk Engine | They do not exist yet (Phases 8, 9). `confirm()` is ready for them |
| Bybit's downloadable recorded books | Needed only for backtests (Phase 10, D-045) |

## Phase 6 — News and event intelligence — COMPLETE

Phase 6 is split: **6a** the source-independent engine, **6b** the adapters for the sources
the user chose (official sources only, D-048).

### Analysis findings (step A, 2026-12-21)
Measured from this environment with a generic client name. "Terms" is what the site itself says.

| Source | Terms, read 2026-12-21 | Result |
|---|---|---|
| OMB schedule of principal federal economic indicators 2027 (PDF) | US government work | **Connected**: all 2027 dates for CPI, PPI, jobs, GDP, PCE |
| New York Fed economic indicators calendar | Allows access "manually or through an automated process", copying with attribution | **Connected**: CPI, PPI, jobs, GDP, PCE with times, month by month |
| BEA calendar (ICS) | US government work, offered for subscription | **Connected**: GDP and PCE until 2027-12-22 |
| Federal Reserve: FOMC calendar, press RSS | Public domain, cite the Board | **Connected** |
| CFTC press RSS | Public domain, acknowledge the CFTC | **Connected** |
| ECB press RSS | Free use, cite the ECB | **Connected** |
| Bank of England news RSS | Personal, non-commercial use | **Connected** |
| Bank of Japan news RSS | Copying with source, not commercial (read through a search result, not on the page itself) | **Connected** |
| Bitcoin Core RSS | No terms published; robots.txt excludes nothing | **Connected** |
| SEC press RSS | Refused with 403 and refers to its policy for automated access. As far as known that asks for contact details in the User-Agent; the policy page itself could not be read | Skipped by the user (2026-12-21) |
| Ethereum blog | Terms forbid robots and automatic access | Dropped |
| Solana status, Coinbase status | robots.txt excludes `/api/`; the terms could not be read | Dropped |
| OKX announcements | Using the API means accepting an API agreement | Dropped: not accepted on the user's behalf |
| US Treasury | Auction data not updated since 2026-10-16; no working press feed found | Dropped |
| BLS and US DOL | **403** | Not circumvented; the calendars above carry the dates |
| Bybit announcements | **403 geo-block** | Not from here. `bybit.statuspage.io` is **not** Bybit's (Coinbase test components) |
| Cointelegraph, The Block, Decrypt | **Forbid** automated collection or AI use without consent | Not chosen |
| DefiLlama | Forbids automated access except the official API; token unlocks are paid (402) | Not chosen; no free source for token unlocks |
| CoinDesk, CNBC, CryptoPanic, GDELT | 429 / 403 / 403 / no answer | Not usable |

### Design (6a)
`storage/event_repo` ← `events/{normalise,feeds,classify,assets,dedup,risk,reaction,service}`.
- **Reports are immutable facts; everything else is derived at a time `t`.** An edited item
  is a new revision. Stories, verification and risk at `t` use only what was retrieved by `t`.
- **Independence is counted per origin, not per publication.**
- The output has a score and restrictions, and no direction.

### Rules (parameters in config `[events]`; initial values unvalidated)
| Rule | Definition |
|---|---|
| Timestamp check | Naive times are rejected; a publication more than 5 min after retrieval is rejected and reported, never repaired |
| Source-local times | Converted with the source's zone; times that do not exist or occur twice at a DST change are rejected |
| Same story | Same canonical URL, or similar titles about compatible assets and venues within the window. Titles that contradict each other (approve / reject, halt / resume, not) never match. A report never moves to another story later |
| Origin | The attributed source if there is one, else the publisher. Near-identical wording = repeat |
| Verification | CONFIRMED: an official source speaking for itself, or ≥ 2 independent news origins. Social media never counts as an origin. Hedged wording = SPECULATION |
| Major scheduled macro | New entries blocked from 30 min before until 15 min after |
| Critical unscheduled | Confirmed → NO TRADE until stable; reported only → entries blocked; social media alone → caution |
| Stable | A minimum hold has passed **and** volatility, spread and depth were all measured normal for the whole stability window. Unmeasured is not stable |
| Exchange outage | Execution venue: data and execution restricted + NO TRADE, until resolved and stable. Another exchange: score only |
| Unknown | No current calendar covering `t` and the next block window, or no news source read recently → entries blocked. One source down or stale → caution with a floor score |
| Score | The highest contribution (impact × verification × relevance × time), so many small stories never add up to a crisis |

### Acceptance criteria (§38)
1. Timestamp consistency. 2. Duplicate events. 3. Verification states. 4. Brussels calendar
rules. 5. Stale news. 6. Source failures. 7. Unverified social media. 8. News cannot directly
trigger trades. Plus: suitable sources integrated (6b), and no future information in any
result (truncation test).

### Status per acceptance criterion (2026-12-21; evidence in TEST_REPORT.md)
| Criterion | Engine | With the chosen sources |
|---|---|---|
| Suitable sources integrated | — | Macro calendars and central banks: yes. Official protocol news: Bitcoin Core only. Exchange announcements, financial and crypto news: **none** (user choice and source terms, D-048) |
| 1. Timestamp consistency | PASS | PASS: live items all have a publication or event time; GDP and PCE agree between OMB and BEA on all 24 dates of 2027 |
| 2. Duplicate events | PASS | PASS: one release from two calendars is one event |
| 3. Verification states | PASS | PASS: official calendar entries are CONFIRMED |
| 4. Brussels calendar rules | PASS (DST weeks, 25-hour day) | PASS: 2027-11-05 shows 13:30, the other checked releases 14:30 |
| 5. Stale news | PASS | PASS: blind for 2 h (news) or 3 days (calendar) → entries blocked |
| 6. Source failures | PASS (simulated) | PASS: real outage without network, and a restart without repeated requests |
| 7. Unverified social media | PASS | PASS by tests only: no social source is connected |
| 8. News cannot trigger trades | PASS (contracts, code scan, symmetry) | PASS: the output has no direction |
| No future information | PASS (truncation); reactions also on real candles | PASS |

Phase 6 is COMPLETE because every acceptance criterion of §38 passes. The missing kinds of
source are a limitation (KNOWN_LIMITATIONS.md): a hack at an exchange is seen late or not at all.

---

## Phase 7 — AI trading committee — COMPLETE

### Analysis findings (step A, 2026-12-21)
- `contracts/committee.py`, the weights and the 75 / 85 thresholds exist since Phase 1. A veto
  already forces NO_TRADE by contract. There is no `committee` package and no AI client.
- The input is small: the real JSON of regime (4 timeframes), BTC influence and event risk for one
  coin is about 21,000 characters. Microstructure comes on top.
- `api.anthropic.com` and `api.openai.com` answer from this environment (401 without a key).
  `generativelanguage.googleapis.com` gives 403 without a key; whether it works with one is unknown.

### Provider options (official price pages read 2026-12-21; USD per 1M tokens, input / output)
Estimate per decision: 15 calls (5 independent, 5 cross-examination, 4 revisions, 1 synthesis),
240,000 input and 37,500 output tokens, without caching discounts. **Not measured**; the real
figure can easily differ by a factor of two. "Month" is 10 decisions a day.

| Model | Price | Per decision | Per month |
|---|---|---:|---:|
| Claude Haiku 5.5 / GPT-6 Luna | 0.10 / 0.50 | 0.04 | 13 |
| GPT-6.1 Terra | 1 / 5 | 0.43 | 129 |
| Gemini Helium | 1.50 / 7.50 | 0.64 | 193 |
| Claude Sonnet 5.6 / GPT-6.2 Sol | 2 / 10 | 0.86 | 257 |
| Gemini Neon | 3 / 15 | 1.29 | 386 |
| Claude Opus 5.6 / Gemini Carbon | 4 / 20 | 1.72 | 515 |
| GPT-6.3 Astra | 8 / 40 | 3.43 | 1,030 |

- Claude Max and Ultra plans include 100 and 200 USD of API credit a month, Team up to 500; Pro
  and Free include none. The credit has to be claimed. Gemini's free tier uses the data to improve
  Google's products.
- With 2,000 USDT of paper capital, 257 USD a month is about 13% of the capital. Nothing shows yet
  that a more expensive model gives better decisions.

### Plan
1. The provider sits behind one interface; model per role, timeout, rate limit, decisions per day
   and a **hard monthly budget** are configuration. Budget reached → no committee → no trade.
2. One immutable, timestamped snapshot for all agents, built by code from Phases 3–6. The agents get
   no tools and no market data beyond it. News text is marked as untrusted content.
3. Rounds: five independent assessments that cannot see each other → cross-examination →
   revision → Head Trader. Initial assessments and disagreements are never overwritten.
4. Code, not the model, computes the score, applies the weights and thresholds and enforces the
   veto. A missing or invalid answer is never filled in: it leads to NO TRADE.
5. Everything is stored: snapshot, prompt version, model id, raw answers, tokens and cost, so a
   decision can be reconstructed.
6. Tests use a scripted provider and cost nothing. A live check follows.
7. Changed on 2026-12-21 (D-070): the user's own Claude Pro subscription through Claude Code
   instead of an API key. Login and keys are never in chat, code or logs.

### Acceptance criteria (§39)
| # | Criterion | Result |
|---:|---|---|
| 1 | Independent agent execution | PASS (scripted) |
| 2 | Invalid AI outputs | PASS (scripted) |
| 3 | Missing agent responses | PASS (scripted) |
| 4 | Contradictory assessments | PASS (scripted) |
| 5 | Risk veto | PASS (scripted) |
| 6 | Head Trader restrictions | PASS (scripted) |
| 7 | Deterministic quantitative inputs | PASS (real stored candles and synthetic data) |
| 8 | Decision reconstruction | PASS (scripted) |

Tests per criterion: TEST_REPORT.md. The check with Claude Haiku 5.5 on the owner's computer passed on
2026-12-22: 15 of 15 answers usable, four rounds in 66 seconds, decision rebuilt from the record, and one
supervisor review (D-136).

---

## Phase 8 — Strategy engine and tournament — COMPLETE

### Analysis findings (step A, 2026-12-21)
- `StrategySignal`, `StrategyVersion` (approval needs 8 stages and a human), `confirm()` for
  breakouts and pullbacks, and room for one candidate per strategy in the committee snapshot exist.
  Missing: pullback math, a strategy interface, strategies, journals, leaderboard, governance.
- The Risk Engine and paper execution come in Phase 9 and the backtester in Phase 10. The Risk
  Engine must be the only place where positions are sized. So this phase accounts in **R** (result
  divided by the initial risk) and has no money amounts.
- Stored history has candles only: no recorded order books and no event collection in the past.
  Strategies must refuse to trade without them. A study of history therefore has to switch those
  two checks off explicitly, and the resulting signals may never reach the committee.
- `Analysis` of a whole history contains the future. Strategies get frames cut at the last closed bar.

### Plan
1. `strategies` (rank 8): `StrategyContext` (frames, regime, BTC influence, microstructure, events)
   with one id for all strategies; common gates and price levels in one base class; strategies A–D
   contain only their own setup rules. Own version and settings per strategy.
2. `quant/pullback.py`: the §9 definition with a volatility-aware range.
3. `tournament` (rank 15): replay of signals on closed 5M bars with one cost model and stop-first
   bars; a separate ledger and journal per strategy; leaderboard on the lower confidence bound,
   never on recent profit; ablation on the same moments.
4. Governance: append-only versions, evidence and status. Approval needs evidence per stage made by
   a run of that kind for exactly those parameters, plus a human at a terminal. A replay of this
   phase never counts as evidence.
5. Only approved versions may give candidates to the committee. None is approved, so: NO TRADE.
6. CLI, read-only API route, tests, planted mistakes, a run on real candles, documentation.

### Acceptance criteria (§40)
| # | Criterion | Result |
|---:|---|---|
| 1 | Identical input data | **PASS.** One context and one id per moment for all strategies. On real candles, 39 moments gave the same id and signals from a history that ends at that moment |
| 2 | Reproducible outputs | **PASS.** A second replay of three coins, on one process instead of three, was identical. A different result under the same id is refused |
| 3 | Consistent execution costs | **PASS.** One cost model outside the strategies; the same signal costs the same for all four |
| 4 | Independent accounting | **PASS.** Own journal, position and figures per strategy, in the database too |
| 5 | Minimum sample size | **PASS.** No rank below 100 closed trades. On real candles, nothing got a rank |
| 6 | Strategy isolation | **PASS.** A strategy gives the same journal alone and among six others, one of which crashes at every moment |
| 7 | No automatic promotion | **PASS.** A perfect record changes no status. Approval needs 8 stages and a person at a terminal |

### Results on real candles (60 days, BTC, ETH, SOL; order flow and events switched off)
| Strategy | Setups | Trades | Average per trade, after costs | 95% interval |
|---|---:|---:|---:|---|
| Trend | 65 | 31 | +0.41 R | −0.11 to +0.93 |
| Momentum | 3 | 3 | +0.01 R | −1.07 to +1.09 |
| Breakout | 1 | 1 | −1.21 R | — |
| Sweep | 0 | 0 | — | — |

This is **no evidence of profitability**: too few trades, an interval that includes zero, one
falling market, only SHORT, and unknown funding. The settings were not adjusted to it (D-083).

---

## Phase 9 — Risk, portfolio, account and paper execution — COMPLETE

### Analysis findings (step A, 2026-12-21)
- `TradeProposal`, `RiskApproval`, `PaperOrder`, `PaperPosition`, `AccountSnapshot`,
  `StateTransition` and the transition table exist. Nothing produces or stores them.
- Instrument specifications are unknown (D-029). The Risk Engine must refuse without them, so the
  phase can be built and tested with specifications that are clearly made up for tests.
- No strategy is approved, so no real proposal can arise yet. Checks on real candles need study
  signals, in a separate account that is marked as a study.
- `tournament.fills` already defines pessimistic fills. The paper engine must agree with it.

### Plan
1. Contracts and configuration: market step, fill, ledger entry, day state, limits of the portfolio.
2. `storage`: migration 0006; append-only ledger, fills and transitions; day state that cannot be
   unlocked or reset; one transaction per step; refusal of a second process with old state.
3. `account` (rank 10): one accounting model derived from the ledger; Brussels day; daily lock.
4. `risk` (rank 11): tier that only goes down, sizing, portfolio limits, correlation, stress,
   liquidation distance. The only place that calculates a size.
5. `state` (rank 12): machine with a condition for every transition.
6. `execution` (rank 13): market and limit entries, partial fills, targets, stops, breakeven,
   funding, liquidation simulation, cancellation, restart.
7. CLI, read-only API, tests, planted mistakes, comparison with `tournament.fills` on real candles,
   documentation.

### Acceptance criteria (§41)
| # | Criterion | Result |
|---:|---|---|
| 1 | Position sizing | Pass: the table of RISK_SPECIFICATION.md §3, costs, rounding, contract rules, both directions; again at the fill |
| 2 | Maximum margin | Pass: 20% per trade, two positions together, available margin after an open loss |
| 3 | Maximum leverage | Pass: the lower of configuration and contract |
| 4 | Daily loss lock | Pass: 299 of 2,000 does not lock and 300 does; open losses count; pending entries cancelled; positions stay managed; midnight in Brussels, winter and summer |
| 5 | Concurrent position limit | Pass: pending entries count too |
| 6 | Daily trade limit | Pass: counted at the fill, kept after a restart |
| 7 | Partial exits | Pass: 40 / 30 / 30, stop moves, partly filled targets |
| 8 | Fees and funding | Pass: every fill, both directions and signs, after partial exits, unknown rates counted |
| 9 | Restart recovery | Pass: restart after every step gives the same database; a crash at 7 places leaves no trace |
| 10 | Duplicate order prevention | Pass: in the engine and again in the database |
| 11 | No real order placement | Pass: no network library or exchange client in the four packages; a complete trade with sockets disabled |

### Verification
- Two separate implementations agree: 250 random markets, and all 35 signals of Phase 8 on real
  candles, give the same exits and the same result in R as `tournament.fills` (largest difference
  0.000005 R, from rounding the quantity).
- One study account over 60 days of real candles of BTC, ETH and SOL with all limits: 19 of the 35 signals
  approved, 16 refused (12 for correlation alone, 3 because the coin was busy, 1 for the daily number and
  correlation). With and without a restart after each bar: the same trades, orders and ledger.
- In all 19 trades the 20% margin limit decided the size, as D-013 predicted. No loss was larger than planned.
- 169 planted mistakes: all caught.
- These trades say nothing about profit: made-up contract specifications, no funding rates, one falling
  market, all SHORT, and strategies without validation.

### Remaining after this phase
- Real contract specifications (D-029): the `probe` on the owner's computer decides how.
- The process that connects live data, committee and paper engine (orchestrator).

---

## Phase 10 — Backtesting and statistical validation — COMPLETE

### Analysis findings (step A, 2026-12-22)
- `PaperEngine` takes the same `MarketStep` for history and live data and has a STUDY account.
- Signals do not depend on the account, so the slow part (analysis) is needed once for all scenarios.
- Trade files are about 30 GB a year for BTC. Bybit's monthly 5M export covers 2020 to January 2025 and
  is small. 50,791 of 50,794 overlapping candles are identical; the other three are the last candle of
  a file that stops halfway, which had not finished.
- Not in history: order book, trade flow, events as they were known, funding (REST only), contract
  specifications, and answers of the committee. None of it may be invented.

### Plan
1. Data: monthly export as a source, faster reading of the trade files, funding by REST, audit.
2. `backtest` (rank 15): signals, market steps, simulation, figures.
3. Limits for passing in `[validation]`, committed before the first real run.
4. Validation: walk-forward, overfitting, neighbours, costs, Monte Carlo, regimes, final test period.
5. Migration 0007, HTML and CSV report, CLI, evidence for the strategy register.
6. Tests for the ten criteria, planted mistakes, leakage check, real run over about 5 years with BTC,
   ETH, SOL and XRP, documentation.

### Acceptance criteria (§42)
| # | Criterion | Result |
|---:|---|---|
| 1 | No lookahead | Pass: every decision gets a view that ends at its last closed candle; decisions recalculated from shortened candles are the same, in tests and on three real periods |
| 2 | No future leakage | Pass: slippage, contract steps and parameter choice use earlier data only; ruining every candle of the final test period changes nothing; a strategy that looks ahead is found |
| 3 | Chronological execution | Pass: signals first, then the next five minutes; the order of the input does not matter; checked independently on 1,970 trades |
| 4 | Correct fees | Pass: by hand in tests; recalculated from raw candles for 1,174 trades |
| 5 | Correct funding | Pass in tests: sign, moment and size. Real rates are not available here, so unknown moments are counted and the unfavourable case is judged |
| 6 | Correct slippage | Pass: by hand, from earlier candles only, grows with size, never better than the standard; recalculated for the same 1,174 trades |
| 7 | Conservative intrabar assumptions | Pass: stop first, gaps at the open, targets must be traded through |
| 8 | Reproducibility | Pass: the full run repeated is identical; another number of processes too; changed code, data or settings give another id |
| 9 | Net performance metrics | Pass: by hand; the account total equals the sum of the trades |
| 10 | Consistent execution assumptions | Pass: one engine, the one of paper trading, for all strategies, settings and scenarios |

### Result of the full run
| Strategy | Trades | Average result per trade (95% interval) | Before costs | Costs | Net | Largest drawdown | Verdict |
|---|---:|---|---:|---:|---:|---:|---|
| breakout 1.0.0 | 113 | −0.17 R (−0.38 to +0.04) | +79 | 293 | −214 USDT | 19% | **Fails** 5 of 6 stages |
| trend 1.0.0 | 874 | −0.17 R (−0.26 to −0.08) | −136 | 1,396 | −1,533 USDT | 85% | **Fails** 5 of 6 stages |
| sweep 1.0.0 | 2 | too few | +57 | 6 | +51 USDT | 2% | Inconclusive: too few trades |
| momentum 1.0.0 | 33 | −0.29 R (−0.76 to +0.19) | −251 | 87 | −338 USDT | 19% | Inconclusive: too few trades |
| All four on one account | 948 | −0.17 R (−0.25 to −0.08) | −149 | 1,434 | −1,583 USDT | 87% | Not approved |

Details and checks: TEST_REPORT.md. What it means for the next phases: there is no strategy to approve. The
Strategy Challenger (Phase 11) may propose new versions; each goes through all stages, with the number of
attempts counted.

### Remaining after this phase
- Funding history, where REST works: `backfill-funding`, then run again.
- The final test period is unused and stays closed until a version passes everything else.

---

## Phase 11 — Trade memory, supervisor and controlled learning — COMPLETE

### Analysis findings (step A, 2026-12-22)
- Proposals, approvals, committee decisions and snapshots are already append-only, so records can be made
  from them afterwards without losing anything. The Risk Engine did not store the regime, the BTC view and the
  events it judged with; now it does.
- Phase 10 stored trades, but not refusals. Repeating its accounts gives both, and the stored trades prove
  that it is the same study.
- No committee score has a result, so calibration can be built and tested but not used.
- Parameters of a strategy are in the configuration; a candidate can live in memory only.

### Plan
1. Contracts, configuration, migration 0008, layers (D-106).
2. Supervisor between committee and Risk Engine: rules first, then one model question (D-107, D-108).
3. Memory: records, results, alternatives, similar setups, lessons, calibration (D-109 to D-111).
4. Challenger: weaknesses, proposals, experiments with counted attempts (D-112 to D-114).
5. Tests for the eight criteria, planted mistakes, the study of Phase 10 in the memory, one real experiment,
   documentation.

### Acceptance criteria (§43)
| # | Criterion | Result |
|---:|---|---|
| 1 | Correct memory storage | Pass: executed, refused and NO TRADE decisions, with gate and reasons; the 1,022 closed trades of the study equal the stored journal |
| 2 | Immutable snapshots | Pass: the id is the hash of the content; the database refuses changes; a change behind its back is noticed when reading |
| 3 | No future information | Pass: later facts are refused; alternatives are made without candles; similar setups give the same answer with and without the later records (43 of 43 on real data); ruined candles after the period change nothing |
| 4 | Sample-size requirements | Pass: no average, lesson or probability below the minimum |
| 5 | Supervisor veto | Pass: 51 cases over seven areas; a refusal stops the trade in the Risk Engine, in a study account too; an approval lifts no other check |
| 6 | Strategy version isolation | Pass: other versions never count as comparable; a candidate gets its own version; the active one, its status and the configuration file stay the same |
| 7 | No automatic risk changes | Pass: a proposal can only name parameters of its own strategy; everything else is compared to be equal |
| 8 | No automatic promotion | Pass: a candidate with perfect verdicts is IN_VALIDATION; final test, paper trading and approval remain |

### Result on real data
The memory of the four-year study (1,850 decisions) shows no alternative that is better or worse for breakout or
trend; sweep and momentum have too few trades. The first real experiment (`breakout 1.0.1`, half the allowed
costs per trade, second look at this history) is **inconclusive**: 27 trades remain and 100 are needed. No
strategy is approved, so the system still answers NO TRADE. Details: TEST_REPORT.md.

### Remaining after this phase
- ~~One review by the real model.~~ Done on 2026-12-22.
- The orchestrator has to call committee, supervisor, Risk Engine and `memory collect` in order (Phase 13).

---

## Phase 12 — Dashboard, reporting and operations — COMPLETE

### Analysis findings (step A, 2026-12-22)
- Every module could be asked from the command line, but nothing ran continuously, so there was nothing live to
  show. The market part of the orchestrator is therefore built now and the trading loop in Phase 13 (D-116).
- The API had five read-only endpoints and no frontend, health check or report existed.
- Account, committee, memory and studies already had complete records. Only the live state and the judgements of
  coins without a trade were not stored.

### Plan
1. Contracts, configuration, migration 0009, live storage.
2. Market process with a scan of every coin after each 5M close (D-116, D-117).
3. Watchdog and reports (D-119, D-120, D-124).
4. API with versions per section, WebSocket, dashboard (D-118, D-121 to D-123).
5. Tests for the eight criteria, planted mistakes, live run, Docker, documentation.

### Acceptance criteria (§44)
| # | Criterion | Result |
|---:|---|---|
| 1 | Dashboard API | Pass: every section has a fixed form that is compared with the types of the frontend, with data, without a database, with an old one and with a broken part |
| 2 | Real-time updates | Pass: only versions travel; repeated messages change nothing; after a lost connection every trade is still shown once |
| 3 | Account reconciliation | Pass: dashboard, account, ledger and reports give the same figures; a planted difference of 1 USDT fails the check |
| 4 | Position history | Pass: open, closed and waiting, each with orders, fills, states and ledger; kept after a restart |
| 5 | Risk visualisation | Pass: balance, margin, open risk, limits, lock, exposure and equity curve, equal to the Risk Engine's own figures |
| 6 | Report generation | Pass: all items of §25; one final report per period; hypothetical results apart |
| 7 | Timezone boundaries | Pass: days of 23, 24 and 25 hours, weeks over two years, trades at 23:55 and 00:05 |
| 8 | System health reporting | Pass: 17 checks, each with a planted fault; unknown blocks; recovery only with valid data |

### Remaining after this phase
- The trading loop itself, and with it the block on new entries at work (done in Phase 13).
- A run of days or weeks. The longest live run so far lasted 12 minutes.

---

## Phase 13 — Integration and certification — COMPLETE

### Analysis findings (step A, 2026-12-22)
- Every part existed and was tested, but no program called them in order. `no_room`, the supervisor and the memory had
  only been called by tests and studies.
- Nothing followed an open position on live prices. The backtest feeds the paper engine with bars; live needs trades,
  and an answer to missed ones.
- The block of the watchdog was an answer without a consequence.

### Plan
1. Trading loop and following of positions (D-127 to D-129, D-133), migration 0010.
2. The block on new entries inside the Risk Engine (D-130), health check of the loop (D-134).
3. Integration tests from raw exchange messages, with the ten faults of §45.
4. Risk audit: a hostile market and an independent recalculation (D-132).
5. The historical process again with the code of this version; live run; certification report.

### Requirements (§45)
| Requirement | Result |
|---|---|
| Complete pipeline | Pass, with a scripted model |
| Ten injected faults, recovery and restrictions | Pass, each in the running program |
| Risk audit, ten rules | Pass |
| Historical certification | Done. **No strategy passed.** Out of sample: not run (D-135) |
| Paper validation | 60 days recommended; not started, because nothing is approved |
| Final report with the four claims apart | CERTIFICATION_REPORT.md |

COMPLETE means that the work of this phase is done and tested. It does not mean that the system earns money.

### Remaining after this phase
- Nothing. Phase 7 and D-029 were closed on 2026-12-22, on the owner's computer.
- A run of weeks, a strategy that passes, and then 60 days of paper trading.

---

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

**Phase 8 — Strategies A–D + tournament registry.** Implemented. **Phase 9 — Money.** Implemented.
**Phase 10 — Backtester.** Implemented.
**Phase 11 — Memory, supervisor, challenger.** Implemented. **Phase 12 — Dashboard and reports.** Implemented.
**Phase 13 — Certification.** Implemented.

## Risks and dependencies

| Risk / dependency | Impact | Mitigation / decision needed |
|---|---|---|
| Bybit REST geo-blocked from this cloud env | Instrument metadata, funding/OI/long-short history and REST gap recovery unavailable | **Decided (D-028):** run on archive + WS. Re-check with `probe` on any new host |
| Instrument specifications (qty step, tick size, limits) are REST-only | The Phase 9 Risk Engine cannot size orders without them | **Decision needed before Phase 9 (D-029)**; never guessed |
| Archive bandwidth | ≈ 30 GB and ≈ 1.5 h per BTCUSDT year | Backfill on the deployment host; size the history before Phase 10 |
| Funding/OI history REST-only | Backtests may lack funding costs | Mark as a data limitation; never estimate |
| Historical order books only from 2023-01-18 and are large | Microstructure backtests limited | Ablation compares with/without; report coverage |
| BTC dominance source | Phase 4 | Choose a reliable public source (decision later) |
| No permitted source for exchange announcements and crypto news | A hack or outage is noticed late, or only through market data | Accepted with choice A (D-048). |
| OMB schedule must be transcribed every year | Without the 2028 schedule entries are blocked from late December 2027 | Yearly task, OPERATIONS.md |
| AI provider and cost | AI cost can exceed any result on 2,000 USDT | **Decided (D-008):** Claude Haiku 5.5, at most 20 USD a month, enforced in code. Through the user's own subscription nothing is billed (D-070) |
| Use of the Pro subscription for a bot | Anthropic can limit or stop it; shared limits | **Accepted by the user (D-070).** Without the AI there is no trade; an API key remains possible |
| The login is only on the user's computer | The live check of Phase 7 is open | The user runs the check there (OPERATIONS.md) |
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

### Session 4 — 2026-12-21 (Phase 4)
- **Current phase:** Phase 4 → **COMPLETE** (all 7 criteria VERIFIED).
- **Completed:** plan; `btc_influence` package (sync, relative, shock, engine, CLI);
  contract and config additions; real-data verification on BTC, ETH and SOL; version 0.4.0.
- **Tests:** 342 passed (Py 3.13 ×3, 3.12 ×3); ruff, format, mypy --strict clean.
- **Blockers:** none. Open: D-036 (BTC dominance), D-008 (AI provider, Phase 7), D-029
  (instrument specs, Phase 9).
- **Exact next action:** when the user says to continue, start Phase 5 step A
  (microstructure): read §13 and §37, re-verify the repository (342 tests), and write the
  "Phase 5 — plan" section: local order book from snapshot + delta with sequence checks,
  trade flow and CVD, liquidity metrics, the liquidation stream, and the two shock inputs
  deferred by D-039.

### Session 5 — 2026-12-21 (Phase 5)
- **Current phase:** Phase 5 → **COMPLETE** (all 8 criteria VERIFIED).
- **Completed:** plan; `microstructure` package (book, metrics, execution, flow, liquidity,
  engine, confirmation, recording, CLI); observer hooks and liquidation stream in `data`; live
  BTC shock inputs; live verification; version 0.5.0.
- **Tests:** 432 passed (Py 3.13 and 3.12); ruff, format, mypy --strict clean.
- **Blockers:** none. Open: D-036 (dominance; left out by default), D-008 (AI provider,
  Phase 7), D-029 (instrument specs, Phase 9).
- **Exact next action:** when the user says to continue, start Phase 6 step A (news and event
  intelligence): read the event sections and §38, re-verify the repository (432 tests), list
  the candidate sources with their licence, cost and reachability from here, put the source
  choice to the user, and write the "Phase 6 — plan" section.

### Session 6 — 2026-12-21 (Phase 6a)
- **Current phase:** Phase 6 → IN_PROGRESS. 6a (engine) TESTED; 6b (sources) not started.
- **Completed:** source research with terms; plan; contracts, config, migration 0002;
  `events` package (normalise, assets, classify, dedup, risk, reaction, feeds, service, CLI).
- **Tests:** 566 passed (Py 3.13 and 3.12); ruff, format, mypy --strict clean.
- **Blockers:** D-048, the choice of sources. No source is named, enabled or contacted by code.
  Open besides that: D-036, D-008 (Phase 7), D-029 (Phase 9).
- **Exact next action:** when the user has chosen, record the choice in D-048, read the terms
  still marked "to be read", write one adapter per source in `events/registry.py` with
  recorded real responses as fixtures, enable them in `[events] enabled_sources`, verify
  live (calendar against a second official source, forced failure, restart), then finish
  the Phase 6 status, bump to 0.6.0 and report.

### Session 7 — 2026-12-21 (Phase 6b)
- **Current phase:** Phase 6 → COMPLETE.
- **Completed:** terms read per source; D-048 recorded as the user's choice (official sources
  only); ten adapters in `events/adapters.py`; coverage as a period (migration 0003); entries
  blocked when the engine is blind; generic User-Agent; fixtures; live verification; 0.6.0.
- **Tests:** 610 passed (Py 3.13 and 3.12); ruff, format, mypy --strict clean.
- **Blockers:** none for Phase 6. Open: SEC contact address (D-048), D-036, D-008 (Phase 7),
  D-029 (Phase 9).
- **Exact next action:** when the user says to continue, start Phase 7 step A (AI trading
  committee): re-read §39 of the master prompt and put the AI provider and its cost to the
  user (D-008) before writing any provider code.

### Session 8 — 2026-12-21 (Phase 7, step A)
- **Current phase:** Phase 7 → IN_PROGRESS. Analysis, provider comparison and plan only; no code.
- **Completed:** SEC feed closed (skipped by the user); official prices read; cost estimate; plan.
- **Tests:** no code changed since 0.6.0 (610 passed).
- **Blockers:** D-008, provider and monthly budget. Open besides that: D-036, D-029 (Phase 9).
- **Exact next action:** when the user has chosen, record D-008 and build plan items 1–6 with
  the scripted provider; then ask for the key and verify live within the budget.

### Session 9 — 2026-12-21 (Phase 7, build)
- **Current phase:** Phase 7 → TESTED. Version 0.7.0.
- **Completed:** plan items 1–6 (snapshot, prompts, provider, engine, score, storage, replay, CLI).
- **Remaining:** the live check with a real model, and measuring tokens, cost and duration.
- **Tests:** 781 passed on Python 3.13 and 3.12; ruff and mypy clean.
- **Blockers:** an API key. The secure credential field of the development environment does not
  accept keys for this provider. The user chose to keep the key on their own computer and to run
  the check there, on 2026-12-22 at the earliest. Open besides that: D-036, D-029 (Phase 9).
- **Exact next action:** the user runs the first live check from OPERATIONS.md and shares
  `data/live-check.json` and the output of `verify`. Then compare cost with the estimate, correct prompts or formats if needed, record the
  results and set Phase 7 to COMPLETE. Then Phase 8 step A.

### Session 10 — 2026-12-21 (Phase 7, own subscription)
- **Current phase:** Phase 7 → TESTED. Version 0.7.1.
- **Completed:** the user chose their Claude Pro subscription instead of an API key (D-070). New
  provider `claude-code`, limits (D-071, D-072), command `check`, new steps in OPERATIONS.md.
- **Remaining:** the live check with a real model; measuring tokens, duration and limit use.
- **Tests:** 817 passed on Python 3.13 and 3.12; ruff and mypy clean.
- **Blockers:** the login exists only on the user's computer, available from 2026-12-22. Open
  besides that: D-036, D-029 (Phase 9).
- **Exact next action:** the user runs the first live check from OPERATIONS.md and shares
  `data/live-check.json` and the output of `verify`. Then correct prompts or formats if needed,
  record the results, set Phase 7 to COMPLETE and start Phase 8 step A.

### Session 11 — 2026-12-21 (Phase 8)
- **Current phase:** Phase 8 → COMPLETE. Phase 7 stays TESTED. Version 0.8.0.
- **Completed:** strategies A–D, tournament, governance, CLI, API route, migration 0005, tests,
  planted mistakes, checks on real candles, documentation.
- **Remaining:** nothing in Phase 8. Validation of the strategies belongs to Phase 10.
- **Tests:** 1037 passed on Python 3.13 and 3.12; ruff and mypy clean.
- **Blockers:** D-029 (instrument specifications) before Phase 9. Open besides that: the live check
  of Phase 7 on the user's computer, and D-036.
- **Exact next action:** decide D-029 with the user, then Phase 9 step A. When the user sends
  `data/live-check.json` and the output of `verify`, finish Phase 7 first.

### Session 12 — 2026-12-21 (Phase 9)
- **Current phase:** Phase 9 → COMPLETE. Phase 7 stays TESTED. Version 0.9.0.
- **Completed:** Account Engine, Risk Engine, state machine, paper execution, migration 0006, CLI, two API
  routes, tests, planted mistakes, checks on real candles, documentation.
- **Remaining:** nothing in Phase 9. Paper trading itself waits for D-029, an approved strategy (Phase 10
  gives the first evidence) and the orchestrator.
- **Tests:** 1269 passed on Python 3.13 and 3.12; ruff and mypy clean.
- **Blockers:** none for Phase 10. Open: D-029, the live check of Phase 7, D-036.
- **Exact next action:** Phase 10 step A: backtester and validation stages on top of the paper engine.
  When the owner sends the output of the live check or of `probe`, handle that first.

### Session 13 — 2026-12-22 (Phase 10)
- **Current phase:** Phase 10 → COMPLETE. Phase 7 stays TESTED. Version 0.10.0.
- **Completed:** five years of candles for four coins, backtester, validation stages, final test lock, report,
  migration 0007, CLI, tests, planted mistakes, full run, repeat, independent recalculation, documentation.
- **Result:** no strategy passed. Nothing was adjusted afterwards (D-105).
- **Remaining:** nothing in Phase 10.
- **Tests:** 1375 passed on each (106 new); ruff and mypy clean.
- **Blockers:** none for Phase 11. Open: D-029, the live check of Phase 7, D-036.
- **Exact next action:** Phase 11 step A, on the owner's instruction: trade memory, similar setups,
  counterfactuals, calibration, supervisor, challenger and learning governance.

### Session 14 — 2026-12-22 (Phase 11)
- **Current phase:** Phase 11 → COMPLETE. Phase 7 stays TESTED. Version 0.11.0.
- **Completed:** supervisor and its check in the Risk Engine, trade memory, alternatives, similar setups,
  calibration, challenger, experiments, migration 0008, two CLIs, tests, planted mistakes, the study of
  Phase 10 in the memory, one real experiment, documentation.
- **Remaining:** nothing in Phase 11.
- **Tests:** 1566 passed on each (191 new); ruff and mypy clean.
- **Blockers:** none for Phase 12. Open: D-029, the live check of Phase 7, D-036.
- **Exact next action:** Phase 12 step A (dashboard and reports), on the owner's instruction.

### Session 15 — 2026-12-22 (Phase 12)
- **Current phase:** Phase 12 → COMPLETE. Phase 7 stays TESTED. Version 0.12.0.
- **Completed:** market process, coin scan, watchdog, reports, API sections and stream, dashboard, backup, JSON logs,
  Docker, migration 0009, tests, planted mistakes, live runs, browser checks, documentation.
- **Remaining:** nothing in Phase 12.
- **Tests:** 1711 passed on each (145 new), 15 of the frontend; ruff, mypy and tsc clean.
- **Blockers:** none to start Phase 13. For a real paper trade: D-029 and an approved strategy (there is none). Open: the
  live check of Phase 7, D-036.
- **Exact next action:** Phase 13 step A (integration and certification), on the owner's instruction.

### Session 16 — 2026-12-22 (Phase 13)
- **Current phase:** Phase 13 → COMPLETE. Phase 7 stays TESTED. Version 0.13.0. All phases are built.
- **Completed:** trading loop, following of positions, block in the Risk Engine, migration 0010, integration tests with
  ten faults, risk audit, historical process repeated, live run, certification report, documentation.
- **Result:** the system works as a whole; no strategy is approved, so it answers NO TRADE.
- **Remaining:** the live check of Phase 7 and `probe`, both on the owner's computer.
- **Tests:** 1790 passed on each (79 new), 15 of the frontend; ruff, mypy and tsc clean.
- **Blockers:** none for the program. For a real paper trade: D-029 and an approved strategy. Open: D-036.
- **Exact next action:** when the owner sends `data/live-check.json`, the output of `verify` and of `probe`: correct
  prompts or formats if needed, set Phase 7 to COMPLETE, and decide D-029.

### Session 17 — 2026-12-22 (installed on the owner's computer)
- **Current phase:** all 13 phases COMPLETE. No strategy is approved, so the system answers NO TRADE.
- **Completed:** installation, 65 days of candles over REST, market process and dashboard running. Three faults found
  there and fixed: specifications not stored, bars before a start missing, a market scan lost. D-029 closed. The real
  model answered every kind of question (D-136), Phase 7 → COMPLETE.
- **Blockers:** none for the program. For a paper trade: an approved strategy (there is none). Open: D-036.
- **Exact next action:** let it run for weeks and look at the reports; then research for a better strategy with the
  challenger, one idea at a time, through every stage.

### Session 18 — 2026-12-22 (research for a better strategy)
- **Completed:** 22 ideas compared on 2020-2021, four built as strategies, three through the complete validation. A stop that
  a strategy moves itself, in studies only (D-141).
- **Result:** three rejected, one stopped. The system still answers NO TRADE.
- **Tests:** 1913 passed on each; ruff and mypy clean.
- **Blockers:** for a paper trade: an approved strategy (there is none). Open: D-036.
- **Exact next action:** the owner chooses how the search goes on. New data says more than more ideas on the same history.

### Session 19 — 2026-12-22 (watching without trades)
- **Completed:** the owner chose to follow `drift` and `chandelier` on live prices without trades (D-145 to D-148). Rules
  written first, then migration 0011, the calculation, the hourly work in the market process, and the dashboard.
- **Result:** none yet. Both strategies stay rejected; the system still answers NO TRADE.
- **Tests:** 1957 passed on each (44 new); ruff, mypy and tsc clean.
- **Blockers:** for a paper trade: an approved strategy (there is none). Open: D-036.
- **Exact next action:** the owner updates the program on their computer. No conclusion under 100 closed trades.

### Session 20 — 2026-12-23 (the ATLAS score on 2H)
- **Completed:** the score of the owner's dashboard rebuilt and compared with the original code; strategy `atlas` (D-149 to D-151).
- **Result:** small advantage in the quick calculation, loss in the real engine. Stopped. The system still answers NO TRADE.
- **Tests:** 2000 passed on each (43 new); ruff and mypy clean.
- **Blockers:** for a paper trade: an approved strategy (there is none). Open: D-036.
- **Exact next action:** as session 19.

### Session 21 — 2026-12-23 (funding rates)
- **Completed:** the owner's computer runs the version with watching. Four ideas with funding rates tested on 2020-2021 (D-152, D-153).
- **Result:** none goes on. No code changed. The system still answers NO TRADE.
- **Blockers:** for a paper trade: an approved strategy (there is none). Open: D-036.
- **Exact next action:** let the watch run. The dashboard should say "no result stored here" instead of "not tested yet".

### Session 22 — 2026-12-23 (AI trial)
- **Completed:** the owner chose an AI that decides for itself, with paper money on an account apart (D-154 to D-159). Rules written before any result (RESEARCH_LOG.md),
  then the language of the strategies, the design, the decisions with a second reader, both accounts, migration 0012 and the page "AI trial".
- **Result:** none yet. The normal system still answers NO TRADE, and no strategy is approved.
- **Tests:** 2086 passed on each; ruff, mypy and tsc clean.
- **Blockers:** none for the trial. For a trade on the normal paper account: an approved strategy (there is none). Open: D-036.
- **Exact next action:** the owner updates the program on their computer. Then look at the first real playbook and the first answers. No conclusion under 100 closed trades.

### Session 23 — 2026-12-23 (AI trial, second version of the design)
- **Completed:** asked by the owner: candles since 2020, the halving cycle as information, every strategy with it also tested without it, and three improvements: a trend
  without a strategy is tried again the next day, the AI sees what it tried before, and a strategy must earn without its five best trades (D-160 to D-166).
- **Found on the way:** testing seven years at once needs too much memory and one bad year hides the rest (now one account per year); the health check of the clock read the whole candle table.
- **Result:** none yet. The running trial goes on with the same accounts. No strategy is approved; the normal system still answers NO TRADE.
- **Tests:** see TEST_REPORT.md.
- **Blockers:** none for the trial. For a trade on the normal paper account: an approved strategy (there is none). Open: D-036.
- **Exact next action:** the owner updates the program on their computer, which then loads the candles since 2020 (some hours) and writes new strategies. No conclusion under 100 closed trades.

### Session 24 — 2026-12-24 (AI trial, liquidations)
- **Completed:** asked by the owner: the AI sees the real liquidations of the last hours, the program keeps them from now on, and estimated liquidation clusters from open interest, as
  information and as words for strategies, always tested with and without (D-167 to D-171).
- **Found on the way:** silence on the liquidation stream looks the same as not listening, also while the computer sleeps. So the time that was heard is stored with it.
- **Result:** none yet. The running trial goes on with the same accounts; all strategies are written again once. No strategy is approved; the normal system still answers NO TRADE.
- **Tests:** see TEST_REPORT.md.
- **Blockers:** none for the trial. For a trade on the normal paper account: an approved strategy (there is none). Open: D-036.
- **Exact next action:** the owner updates the program on their computer, which then loads the candles and open interest since 2020 (some hours) and writes new strategies. After some days: does the
  estimate agree with the real liquidations? No conclusion about the trial under 100 closed trades.

### Session 25 — 2026-12-24 (launcher)
- **Completed:** asked by the owner: a launcher for a Mac that starts both programs after login, keeps them running and installs new versions from `main` (D-172 to D-175).
- **Tests:** see TEST_REPORT.md. Not run on a Mac yet.
- **Blockers:** none. Open: D-036.
- **Exact next action:** the owner installs it once at the computer (one command, OPERATIONS.md), which is also the update to the version with the liquidations.

### Session 26 — 2026-12-25 (what the AI is waiting for)
- **Completed:** the launcher of session 25 was installed on the owner's Mac and works: both programs run, database 13, the version of `main` is followed. Asked by the owner: a part of the
  dashboard that shows what the AI is waiting for (D-176, D-177).
- **Tests:** see TEST_REPORT.md.
- **Blockers:** none. Open: D-036.
- **Also:** the first loading of all history stopped at one wrong candle of Bybit; fixed (D-178).
- **Exact next action:** merge. The launcher installs it, and the loading goes on where it stopped.

### Session 27 — 2026-12-25 (the dashboard on a phone)
- **Completed:** PR #11 merged. Asked by the owner: the dashboard on the phone through Tailscale (D-179).
- **Tests:** see TEST_REPORT.md.
- **Blockers:** none. Open: D-036.
- **Exact next action:** merge when the AI has written its new strategies, because an update starts that work again. Then the owner installs Tailscale and runs `scripts/phone.py on` once.

### Session 28 — 2026-12-30 (the practice account)
- **Completed:** PR #12 merged; the dashboard was opened on another device through Tailscale. Asked by the owner after a week without a trade: a practice account on which the AI must choose (D-180).
- **Seen on the owner's computer:** the first playbook written with all candles since 2020 kept none of its ten strategies, so the strict trial has only the AI's own judgement.
- **Tests:** see TEST_REPORT.md.
- **Blockers:** none. Open: D-036.
- **Exact next action:** merge; the launcher installs it. Then look at the first real choices. No conclusion under 100 closed trades.
