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
  "version": "0.11.0",
  "execution_mode": "paper",
  "paper_trading_only": true,
  "live_trading_available": false,
  "config_version": "1.0.0",
  "config_fingerprint": "<sha256 of canonical validated config>",
  "server_time_utc": "2026-12-21T14:00:39.860382+00:00"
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
The four strategies with version, permitted regimes, status, passed stages and whether they may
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
`report`, `similar`, `show`) and `python -m btcbot.challenger` (`ideas`, `propose`, `test`, `final`, `list`).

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

## Planned (not implemented — do not rely on these)
| Endpoint | Phase | Purpose |
|---|---|---|
| `GET /api/v1/market/overview` | 2–4 | BTC price, regime, influence, breadth, funding |
| `GET /api/v1/scanner` | 3–8 | Ranked candidates: LONG / SHORT / NO TRADE |
| `GET /api/v1/committee/{decision_id}` | 12 | Agent assessments, debate, veto |
| `GET /api/v1/system/health` | 2+/13 | Detailed watchdog state |
| `GET /api/v1/reports/{daily|weekly|monthly}` | 12 | Reports in Brussels time |
| `WS /api/v1/stream` | 12 | Real-time dashboard updates |
