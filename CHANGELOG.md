# CHANGELOG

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
