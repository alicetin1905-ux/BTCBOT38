# DECISION LOG

| ID | Date | Decision | Rationale | Status |
|---|---|---|---|---|
| D-001 | 2026-12-21 | Treat as greenfield | Remote repo had 0 bytes, no branches, no commits | Final |
| D-002 | 2026-12-21 | Python ≥3.12, `src/btcbot` layout, uv, hatchling | Spec stack; uv available; reproducible lockfile | Final |
| D-003 | 2026-12-21 | `Decimal` for all money/price/qty in contracts; floats **rejected** at boundaries. Quant internals may use numpy float64 and convert at the boundary | Exactness for accounting; Bybit sends decimal strings | Final |
| D-004 | 2026-12-21 | Contracts are frozen, `extra=forbid`; datetimes strict + UTC-normalised; epoch ints rejected | Immutability for audit; ms-vs-s epoch ambiguity removed | Final |
| D-005 | 2026-12-21 | Config in TOML via stdlib `tomllib` with `parse_float=Decimal`; **no env-var overrides of values**; SHA-256 fingerprint | No extra dependency; no silent risk changes; reproducibility | Final |
| D-006 | 2026-12-21 | Ranked layers enforced by an AST test; AI packages cannot import account/risk/execution/state | Makes "AI cannot bypass Risk Engine" structural | Final |
| D-007 | 2026-12-21 | SQLite (WAL) first with numbered SQL migrations; Postgres only if needed | Spec allows it; single-user paper system | Proposed (Phase 2) |
| D-008 | 2026-12-21 | AI provider/model for the committee | Not needed until Phase 7. Needs user choice + credential | **OPEN** |
| D-009 | 2026-12-21 | Data via `DataSource` adapters: WS (live), REST (init/recovery/history), public archive (history fallback); archive candles tagged `bybit.archive` | REST geo-blocked from cloud env; archive reachable | Proposed (Phase 2) |
| D-010 | 2026-12-21 | Trade state machine transition table lives in `contracts.trading` | Single definition used by state machine, backtester and tests | Final |
| D-011 | 2026-12-21 | Fee defaults taker 0.055%, maker 0.020% | Bybit non-VIP derivatives schedule as understood; **must be verified** against the current schedule | Assumption |
| D-012 | 2026-12-21 | Pullback acceptance range 0.15–0.60% around the 0.30% reference | Spec requires a configurable range; values are initial and **unvalidated** | Assumption |
| D-013 | 2026-12-21 | Report, do not change, that the 20% margin × 5x cap limits risk below 5% for stops < 5% | Spec forbids silent risk changes | Final (awaiting user awareness) |
| D-014 | 2026-12-21 | Added startup contradiction checks (positions×risk ≤ daily loss; positions×margin ≤ 100%; positions ≤ trades/day) | Spec §30 "reject contradictory risk settings"; current values pass | Final |
| D-015 | 2026-12-21 | Trade Supervisor built in Phase 11 (per spec); until then the Risk Engine is the last gate | Supervisor can only reduce risk; its absence cannot add risk | Final |
| D-016 | 2026-12-21 | API binds 127.0.0.1 by default, read-only, no auth yet | Nothing sensitive exposed in Phase 1; auth decision before remote deployment | Proposed |
