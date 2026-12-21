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
curl -s -o /dev/null -w "%{http_code}\n" https://api.bybit.com/v5/market/time   # expect 200
```
A `403` with a CloudFront geo message means REST is blocked from that host (see
KNOWN_LIMITATIONS.md).
