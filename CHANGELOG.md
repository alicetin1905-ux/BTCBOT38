# CHANGELOG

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
