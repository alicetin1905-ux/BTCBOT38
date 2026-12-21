# TEST REPORT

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
Market data, indicators, strategies, committee, risk engine sizing, execution,
persistence, backtests, dashboard. They belong to Phases 2–13.
