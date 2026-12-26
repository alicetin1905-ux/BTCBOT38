# API DOCUMENTATION

Base URL (default): `http://127.0.0.1:8000`. Interactive OpenAPI docs: `/docs`.
The API is **read-only**. No endpoint can place orders, change balances or change risk
limits.

## Implemented

### `GET /health`
Liveness and mode information.
```json
{
  "status": "ok",
  "version": "0.13.0",
  "execution_mode": "paper",
  "paper_trading_only": true,
  "live_trading_available": false,
  "config_version": "1.0.0",
  "config_fingerprint": "<sha256 of canonical validated config>",
  "server_time_utc": "2026-12-21T14:00:39.860382+00:00",
  "database_present": true
}
```

### `GET /api/v1/config`
The effective validated configuration, as loaded at startup. Decimals are returned as
strings so they round-trip exactly.
```json
{
  "config_fingerprint": "…",
  "config": { "execution": {"mode": "paper", …}, "risk": {"risk_per_trade_pct": "5.0", …}, … },
  "derived": { "max_notional_pct_of_equity": "100.00", "min_stop_pct_for_full_risk": "5.00" }
}
```

### `GET /api/v1/tournament`
The strategies with version, permitted regimes, status, passed stages and whether they may
give candidates, plus the newest stored replay (`TournamentRun`, see DATA_DICTIONARY.md). The
database is opened read-only. Without a database or a run: `status` and `latest_run` are `null`.
```json
{
  "note": "a signal replay is not a backtest and proves no profitability",
  "strategies": [{"strategy_id": "breakout", "version": "1.0.0", "status": "RESEARCH",
                  "stages": {}, "may_give_candidates": false, …}, …],
  "latest_run": {"run_id": "…", "results": […], "limitations": […], …}
}
```
### `GET /api/v1/account`
The simulated account: `kind` (`PAPER` or `STUDY`), `account` (balance, equity, margin, PnL, fees,
funding, trades today, lock) and `day`. Without an account: `null`. Values are at the last known prices;
`as_of` says from when.

### `GET /api/v1/positions`
`open` (with last price, its time and unrealised PnL), `pending` entry orders and `closed` trades.
Both answers carry `"execution_mode": "paper"`.

### `GET /api/v1/dashboard`
The configured coins, the reporting timezone and the current version of every section.

### `GET /api/v1/dashboard/{section}?symbol=BTCUSDT`
One part of the dashboard. `symbol` matters for `structure`, `liquidity`, `orderflow` and `btc`.

| Section | Content |
|---|---|
| `market` | Price, 24 h change, funding, open interest and spread per coin; BTC regime, influence and breadth |
| `scanner` | Every coin: decision, signal, levels, cost, BTC influence, order book, event risk and all reasons |
| `committee` | The last 50 decisions, and the newest in full: agents, debate, disagreements, veto |
| `strategies` | Status, validation stages and study results per version, and results on paper, apart |
| `watching` | Strategies followed without trades: since when, hypothetical figures, trades and open positions, what is missing |
| `trading` | Open positions, waiting orders, closed trades and their figures |
| `risk` | Balance, equity, margin, open risk, limits, lock, exposure and the equity curve |
| `structure`, `liquidity`, `orderflow`, `btc` | The analysis of one coin |
| `events` | Event risk per coin, calendar, publications and the health of the sources |
| `memory`, `supervisor` | Remembered decisions, lessons, experiments; reviews |
| `system` | The 18 health checks, what blocks new entries, changes and data problems |
| `reports` | The stored reports |

Every answer has the same envelope:
```json
{"section": "risk", "version": "…", "status": "OK", "generated_at": "…", "as_of": "…",
 "missing": ["what is not known, in words"], "paper_trading_only": true, "data": {…}}
```
`status`: `OK`, `PARTIAL` (see `missing`), `STALE` (last known values, too old to act on), `EMPTY` (nothing yet)
or `ERROR` (HTTP 500; the other sections go on). Something unknown is `null`, never 0. An unknown section or a coin
outside the universe gives `404`.

### `WS /api/v1/stream`
Says which sections changed: `{"type": "versions", "at": "…", "versions": {"risk": "…"}}`. The first message has all
of them, later ones only what changed, and an empty one every 10 seconds shows that the connection lives. There is no
data in it: a client fetches the section again and replaces it, so nothing can appear twice. What a client sends is
ignored. A page of another site is refused.

### Details
| Endpoint | Content |
|---|---|
| `GET /api/v1/committee/{decision_id}` | One decision in full |
| `GET /api/v1/positions/{position_id}` | One position with its orders, fills, states and ledger entries |
| `GET /api/v1/reports/{report_id}` | A stored report as JSON |
| `GET /api/v1/reports/{report_id}/page` | The same as one HTML page |

The dashboard itself is served on `/`. Requests with another host name in the address than 127.0.0.1, localhost or
`BTCBOT_ALLOWED_HOSTS` get `400`, except the names that `scripts/phone.py on` wrote next to the database.

There is no endpoint to approve a strategy, place an order or change a position. `POST` to any of these paths returns `405`.

## Command-line interface (Phase 2)
Phase 2 adds **no HTTP endpoints**. Market data is operated through
`python -m btcbot.data` (`probe`, `discover`, `backfill-archive`, `backfill-rest`, `live`,
`quality`); see OPERATIONS.md for arguments and output.

Phase 3 adds **no HTTP endpoints** either. Analysis runs through
`python -m btcbot.regime` (`analyse`, `verify`); see OPERATIONS.md. Phase 4 adds none
either: `python -m btcbot.btc_influence` (`assess`, `scan`, `shocks`, `verify`). Nor does
Phase 5: `python -m btcbot.microstructure` (`live`, `replay`), or Phase 7:
`python -m btcbot.committee` (`check`, `snapshot`, `decide`, `spend`, `show`, `verify`). Phase 8:
`python -m btcbot.tournament` (`strategies`, `signals`, `replay`, `leaderboard`, `journal`, `approve`). Phase 9:
`python -m btcbot.execution` (`open`, `status`, `history`). Phase 11: `python -m btcbot.memory` (`collect`, `study`,
`report`, `similar`, `show`) and `python -m btcbot.challenger` (`ideas`, `propose`, `test`, `final`, `list`). Phase 12:
`python -m btcbot.orchestrator`, `python -m btcbot.watchdog`, `python -m btcbot.reporting` (`due`, `make`, `list`, `export`) and
`python -m btcbot.storage backup`.

## External APIs consumed
All market and event data is public and unauthenticated. The AI provider is the only service with
a key. That key cannot trade, and nothing about the user or the account is sent.

| Host | Paths | Used for |
|---|---|---|
| `api.bybit.com` / `api.bytick.com` | `/v5/market/{time, instruments-info, kline, tickers, funding/history, open-interest, account-ratio, orderbook}` (allow-list in `data/rest_client.py`) | Instruments, historical klines, funding, OI, long/short ratio |
| `stream.bybit.com` | `/v5/public/linear` only (private paths rejected) | Live tickers, klines, order book, trades, liquidations (`allLiquidation`) |
| `api.anthropic.com` | `/v1/messages` through the official SDK | Committee answers (Phase 7) and the supervisor's question (Phase 11). Sends the market snapshot and the agents' own texts |
| `public.bybit.com` | `/trading/{SYMBOL}/{SYMBOL}{YYYY-MM-DD}.csv.gz` | Historical trades → candles |

Config validation restricts these URLs to these hosts and schemes. The client refuses any
REST path outside the allow-list before sending a request.
