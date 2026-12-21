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
| 3 | Quant analysis and market structure | NOT_STARTED | |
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

## Roadmap for Phases 2–13

Each phase follows the §46 workflow: analyse → plan → implement → test → verify →
document → checkpoint → report.

**Phase 2 — Market data engine.** Implemented; see the Phase 2 section above.

**Phase 3 — Quant.** Pure functions over pandas/numpy with documented warm-up periods.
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
