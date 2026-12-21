# OPERATIONS

## Requirements
Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/). No exchange credentials are needed,
and none are accepted.

## Setup
```bash
uv sync                      # creates .venv from uv.lock (includes dev tools)
```

## Quality gates (run before every commit)
```bash
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

## Run the API
```bash
uv run python -m btcbot.api                     # http://127.0.0.1:8000
curl -s localhost:8000/health
```
Environment variables:
| Variable | Default | Purpose |
|---|---|---|
| `BTCBOT_CONFIG` | `config/default.toml` | Which config file to load (selects a file; it cannot override values) |
| `BTCBOT_HOST` | `127.0.0.1` | Bind address |
| `BTCBOT_PORT` | `8000` | Port |

If the configuration is invalid or contradictory, the process exits at startup with a
`ConfigError` describing the problem.

## Changing configuration
1. Edit the TOML file and bump `config_version`.
2. For any `[risk]` change, add a DECISION_LOG.md entry and get explicit user approval.
3. Run the quality gates. Restart. Check the new `config_fingerprint` on `/health`.

## Checking Bybit reachability on a new host
```bash
uv run python -m btcbot.data probe     # REST, WebSocket and archive in one go
curl -s -o /dev/null -w "%{http_code}\n" https://api.bybit.com/v5/market/time   # expect 200
```
A `403` with a CloudFront geo message means REST is blocked from that host (see
KNOWN_LIMITATIONS.md). The client never retries a 403: Bybit treats repeated
forbidden requests as abuse and can ban the IP for about 30 minutes.

## Market data CLI (Phase 2)
All commands print JSON. The database defaults to `data.db_path` (`data/btcbot.sqlite`);
override it with `--db PATH` (before the command name). Migrations run automatically.

| Command | What it does | Needs |
|---|---|---|
| `probe` | Checks REST, WebSocket and archive reachability | network |
| `discover` | Fetches all linear USDT perpetual instruments; reports new symbols and metadata changes | REST |
| `backfill-archive --symbol S --days N [--end YYYY-MM-DD] [--timeframes 5,15,30,60,240,D]` | Streams N completed UTC days of trades from public.bybit.com, builds 5M bars and resamples | archive |
| `backfill-rest --symbol S --timeframe TF --days N` | Fetches klines via REST (confirmed bars only) | REST |
| `live --symbols A,B --timeframes 5 [--depth 50] [--seconds 60] [--force-reconnect-after S]` | Runs the live WebSocket service; prints message counts, reconnects and an `entries_allowed` timeline | WebSocket |
| `quality [--limit 20]` | Shows the newest data-quality events | — |

Examples:
```bash
uv run python -m btcbot.data backfill-archive --symbol BTCUSDT --days 30
uv run python -m btcbot.data live --symbols BTCUSDT,ETHUSDT --seconds 120 --force-reconnect-after 60
uv run python -m btcbot.data quality --limit 50
```

Notes:
- Re-running a backfill is safe: identical bars count as duplicates. A bar that differs from
  the stored one is recorded as `REVISION_CONFLICT` and the stored bar is **kept**.
  Investigate before deleting anything.
- Archive throughput measured in the dev environment: about 14.5 s and 70–90 MB per
  BTCUSDT day (≈ 30 GB and ≈ 1.5 h per year of BTCUSDT). Plan bandwidth before a long backfill.
- A REST failure from `discover`/`backfill-rest` is recorded as a quality event
  (`ACCESS_BLOCKED` CRITICAL for 403, `API_ERROR` WARNING otherwise) before the command
  exits with code 2.
- `live` holds the latest order-book **snapshot** only. Deltas are not applied before
  Phase 5, so the output shows the snapshot's age. It is not a current book.

## Analysis CLI (Phase 3)
`python -m btcbot.regime --db PATH <command>` reads stored candles (read-only) and prints JSON.

| Command | What it does |
|---|---|
| `analyse [--symbol BTCUSDT] [--timeframe 240] [--at ISO-8601]` | Totals per structure type, plus a snapshot at the last close (or `--at`): indicators, trend, regime with reasons, latest swings, valid events, nearest S/R, active zones |
| `verify [--symbol BTCUSDT] [--timeframe 240] [--points 60]` | Lookahead check: analyses the first *k* bars at ~`points` cut-offs (plus every segment start) and compares with the full analysis viewed at the same time; also checks determinism. Exit code 1 on any mismatch |

Notes:
- Run `backfill-archive` first. The regime needs 113 bars of warm-up (ATR 14 plus a
  100-bar ATR% window): about 19 days of 4H bars (measured on real data). EMA 200 needs
  200 bars (≈ 34 days of 4H); until then it is simply absent from the output.
- `--at` must carry a UTC offset, e.g. `2026-12-20T12:00:00+00:00`.
- Analysis parameters are in `[quant]` / `[regime]`. They are unvalidated (D-033); change
  them only with a DECISION_LOG entry.

## BTC influence CLI (Phase 4)
`python -m btcbot.btc_influence --db PATH <command>` reads stored candles and prints JSON.
It needs BTCUSDT on 5M / 15M / 1H / 4H, and 1H for the target and ETHUSDT.

| Command | What it does |
|---|---|
| `assess [--symbol ETHUSDT] [--direction LONG] [--at ISO-8601]` | One assessment with score, stance, evidence, unavailable inputs and reasons |
| `scan [--symbol] [--hours 168] [--step-minutes 60]` | Count of stances per direction over a period |
| `shocks [--limit 20]` | BTC shock triggers in the stored 5M history |
| `verify [--symbol] [--hours 336] [--points 20]` | Lookahead check of the assessments. Exit code 1 on any mismatch |

`UNAVAILABLE` usually means too little history (about 19 days of 4H bars are needed), a
missing timeframe, or a gap within the last 24 hours of 5M bars. The reasons say which.
