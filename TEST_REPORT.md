# TEST REPORT

## Phase 2 — Market data engine — 2026-12-21

### Automated checks
| Check | Command | Result |
|---|---|---|
| Unit + guard tests (Py 3.13.18) | `uv run pytest -q` | **215 passed**, 0 failed, 0 warnings (≈1.6 s) |
| Unit + guard tests (Py 3.12.3) | `uv run --python 3.12 --isolated pytest -q` | **215 passed** |
| Lint / format | `uv run ruff check .` / `uv run ruff format --check .` | clean (61 files) |
| Types | `uv run mypy` (strict; src + tests + scripts) | clean (49 files) |

Network is never used by the test suite. REST behaviour is tested with `httpx2.MockTransport`
against Bybit's **official documentation examples** and the real geo-block body
(`tests/fixtures/bybit_rest_doc_examples.json`). WS parsing is tested with **real recorded
messages** (`tests/fixtures/bybit_ws_recorded.jsonl`, recorded 2026-12-21). WS recovery is
tested with scripted fake sockets.

### New tests (95)
| File | Tests | Covers |
|---|---:|---|
| `test_bybit_parse.py` | 15 | REST klines newest-first → ascending, confirmation by server time, unsupported interval, instruments (non-linear filtered, optional min notional), funding, OI, long/short, ticker snapshot+delta, order book snapshot/delta, trades, malformed input → ParseError |
| `test_quality.py` | 8 | gap detection incl. edges, duplicates, out-of-order, stream order guard, freshness (never-received = stale, unknown kind raises) |
| `test_storage.py` | 12 | migrations (atomic, recorded, unknown version refused), candle insert/duplicate/**conflict keeps original**, unconfirmed rejected, source preference, Decimal round-trip, instruments/funding/OI/long-short idempotency, quality events |
| `test_rest_client.py` | 13 | path allow-list (private paths refused before sending), **403 geo/ban never retried**, retries for 429/5xx/10006/10016/timeouts with backoff, other retCodes raise, malformed JSON, rate limiter, pagination (klines/funding backwards, OI/instruments cursor) |
| `test_ws_client.py` | 11 | private URL refused, batch subscribe, subscribe failure → CRITICAL event, receive timeout → reconnect + resubscribe, server close, connect failures back off, **backoff resets after a healthy connection**, forced reconnect, ping, **prompt stop**, **dead connection whose close never returns cannot hang reconnection** |
| `test_archive_resample.py` | 12 | ms timestamps without float, **Bybit kline convention** (open = previous close, H/L include it, empty window = flat zero-volume bar), tie order, no carry-in → leading bars skipped, bad rows rejected, format change fails loudly, gzip streaming/errors, exact resampling, partially covered and **incomplete windows skipped** |
| `test_ingest_live.py` | 18 | ingest events, gap vs last stored bar, older backfill not a gap, missing ranges, REST gap recovery, archive backfill (missing day, **carry-in across days / from store / from previous file**, idempotent re-run), metadata change, live routing with recorded messages, confirmed-only persistence, out-of-order/malformed dropped, reconnect clears snapshot state and **resets message ordering**, missing snapshot → one resubscription, REST failure → quality event, CLI records an access block |
| `test_config.py` (+6) | 31 | `[data]` URLs restricted to Bybit public hosts/paths |

### Live verification against real Bybit (this environment)
| Check | Method | Result |
|---|---|---|
| Reachability | `python -m btcbot.data probe` | WS **OK**; archive **OK**; REST **403 geo-block**, classified `geo_block` |
| Live market updates | `live --symbols BTCUSDT,ETHUSDT,SOLUSDT --seconds 150` (final code) | 29,411 messages (tickers 4,315, klines 401, order book 20,606, trades 4,089); **0 parse errors, 0 out-of-order, 0 resyncs**; entries never blocked |
| WS recovery | same run, forced disconnect at 60 s | reconnected + resubscribed (connects 2, disconnects 1); data resumed; DISCONNECT and RECONNECT events recorded; ticker/book/ordering state reset |
| Confirmed bar persistence | `live` run across a 5M boundary (final code) | 3 confirmed `bybit.ws` bars stored (BTCUSDT, ETHUSDT, SOLUSDT at the same open time); forming bars not stored; 0 parse errors |
| Reconnect stress | 6 symbols, forced disconnect every 15 s for 100 s (final code) | 6 disconnects → 6 reconnects, 29,266 messages, **0 parse errors, 0 out-of-order**, all 6 tickers live, entries blocked 2 s in total |
| Stale data | live run with the first connection frozen after 20 s (real data, harness wraps the socket; final code) | t=0.5 s fail-closed (nothing received); 1.5 s fresh; **30.1 s order book stale (10 s limit) → entries blocked**, CRITICAL STALE events; 50.0 s receive timeout → DISCONNECT; 56.0 s reconnected; 56.6 s fresh → entries allowed |
| Archive backfill | `backfill-archive --symbol BTCUSDT --days 9 --end 2026-12-20` (fresh DB) | 31.1 M trades in 176 s; 463 bars/day (5M…D); M5 2,592/2,592, M15 864, M30 432, H1 216, H4 54, D1 9: **0 gaps, 0 issues**; every 5M open = previous close |
| Idempotency | same 2-day backfill run twice | 2nd run: inserted 0, duplicates 828, conflicts 0 |
| Revision protection | re-ingest a day over bars built by the earlier (wrong) convention | 223 `REVISION_CONFLICT` events, stored bars **kept**, 240 identical bars = duplicates |
| Archive vs Bybit klines (convention) | live trades aggregated to 1M vs confirmed `kline.1` on the same connection, 10 symbols, 10 min | **65/65 bars exact on O, H, L, C, V**, including 12 no-trade minutes (flat bars, volume 0) |
| Archive vs Bybit MT4 export | `scripts/verify_archive_vs_mt4.py` (production backfill path) | BTCUSDT 2024-11-01, ETHUSDT 2024-06-15, SOLUSDT 2023-03-10: **72/72 hours exact on all five fields** |
| REST failure handling | `discover`, `backfill-rest` | fail in ≈0.7 s (no retries), exit code 2, `ACCESS_BLOCKED` CRITICAL event recorded |

### Defects found by live verification (fixed before commit)
1. **Archive candle convention.** The first implementation used the first trade as the open
   and emitted no bar for windows without trades. The live cross-check showed close/volume
   exact but the open wrong in 13/21 bars. Bybit opens a bar at the previous close, includes
   that in high/low, and emits flat zero-volume bars. Fixed (D-019); regression tests added.
2. **Resample from incomplete windows.** A higher-timeframe bar was built even when some of its
   5M bars were missing. It now requires every sub-bar.
3. **WS reconnect could hang on close.** On a dead connection `close()` never completed, so
   recovery stalled indefinitely. Close is now bounded and drains incoming frames; regression
   test fails without the fix.
4. **Shutdown waited for close timeout.** The library pauses socket reads when its queue is
   full, so the close handshake reply could not be read. Fixed by draining during close.
5. **Misleading live output.** The CLI printed the last order-book snapshot as if it were the
   current book (it can be minutes old; deltas are not applied before Phase 5). Renamed to
   `last_book_snapshot` and printed with its age.
6. **REST blocks were not logged.** They are now recorded as `ACCESS_BLOCKED` events.
7. **Snapshot dropped after reconnect.** The per-stream order guard was not reset on reconnect.
   A new connection's snapshot can carry an older exchange timestamp than the old
   connection's last delta, so it was dropped as out-of-order and every later delta failed
   ("delta before any snapshot", 299 in a 60 s run). The guard now resets on reconnect. A
   stream that loses its snapshot anyway requests one resubscription instead of staying broken.
8. **Backoff escalated across healthy connections.** The retry counter only reset on a clean
   return, so each drop of a working connection waited longer (1, 2, 4 … 32 s); in the stress
   run the 6th reconnect never happened in time. It now resets after any connection that
   delivered data.

### Not verified live here
REST endpoints (instrument discovery, REST klines, funding / OI / long-short history, REST gap
recovery) are blocked by the geo-block. They are tested only against documented formats and
must be run live on a host where REST works (see IMPLEMENTATION_PLAN.md).

## Phase 1 baseline — 2026-12-21

Repository state before Phase 1: empty. There were no pre-existing tests and no
pre-existing failures.

| Check | Command | Result |
|---|---|---|
| Unit + guard tests (Py 3.13.18) | `uv run pytest -q` | **120 passed**, 0 failed, 0 warnings |
| Unit + guard tests (Py 3.12.3) | same, in a separate 3.12 env | **120 passed** |
| Lint | `uv run ruff check .` | clean |
| Format | `uv run ruff format --check .` | clean |
| Types | `uv run mypy` (strict, pydantic plugin; src + tests) | clean (26 files) |
| Runtime | `python -m btcbot.api` + curl | `/health` 200 paper-only; `/api/v1/config` 200 with derived values; POST → 405 |
| Runtime (negative) | start with `mode = "live"` config | process refuses to start (ConfigError on `execution.mode`) |

### Test inventory
| File | Tests | Covers |
|---|---:|---|
| `test_time.py` | 10 | naive rejection, epoch ms (sample from live Bybit message), Brussels 23h/24h/25h days, UTC→Brussels date boundary |
| `test_contracts_market.py` | 24 | OHLC invariants, grid alignment, float/NaN/naive/epoch-int rejection, no synthetic source, immutability, JSON round-trip, order-book sorting/crossing, ticker, instrument |
| `test_contracts_analysis.py` | 9 | swing confirmation, **lookahead rejection**, liquidity zones, microstructure sync rule, BTC opposition rule, news has no direction, social-media corroboration |
| `test_contracts_trading.py` | 30 | brackets LONG/SHORT, signals, risk approval invariants, **no stop widening**, **no averaging down**, orders, state table completeness/reachability, illegal transitions, **risk approval unavoidable before entry**, equity identity, committee veto/snapshot/weights, strategy approval governance, backtest accounting identities |
| `test_config.py` | 25 | spec values loaded exactly, Decimal parsing, margin-cap interaction, fingerprint, 19 invalid/contradictory configs rejected, malformed/missing file, env selection |
| `test_architecture.py` | 5 | every package registered, layering, AI cannot import money modules, acyclic imports |
| `test_paper_only.py` | 13 | no private endpoints/signing/live libs in source, live mode rejected, positions pinned to paper |
| `test_api.py` | 4 | health, config endpoint, no mutating routes, refuses to start with invalid config |

### Not tested yet (no code exists for these)
Indicators, strategies, committee, risk engine sizing, execution, trade persistence,
backtests, dashboard. They belong to Phases 3–13.
