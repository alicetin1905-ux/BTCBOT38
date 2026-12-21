# IMPLEMENTATION PLAN — authoritative progress record

Statuses: NOT_STARTED · IN_PROGRESS · BLOCKED · IMPLEMENTED · TESTED · VERIFIED · COMPLETE.
A phase is COMPLETE only when **all** its acceptance criteria pass.
At the start of every session, re-verify this file against the repository. Do not trust
earlier claims.

## Phase overview

| # | Phase | Status | Notes |
|---:|---|---|---|
| 1 | Repository audit and system architecture | **COMPLETE** | 2026-12-21. See below |
| 2 | Market data engine | NOT_STARTED | Bybit REST geo-blocked from the cloud dev env (see Risks) |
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

## Roadmap for Phases 2–13

Each phase follows the §46 workflow: analyse → plan → implement → test → verify →
document → checkpoint → report.

**Phase 2 — Market data engine.** `storage` (SQLite, migrations), `data` (async REST
client with rate-limit/backoff; WS client with heartbeat, reconnect and resubscribe;
archive adapter that aggregates trade dumps into candles; normaliser to contracts; gap,
duplicate, out-of-order and staleness detection), minimal `watchdog` freshness signal.
Verification: live WS ingest; archive backfill of 365 days of 5M candles for BTCUSDT;
REST paths tested against recorded fixtures here and checked live on a host where REST is
reachable.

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
| Bybit REST geo-blocked from this cloud env | Phase 2 instrument metadata, funding/OI history and REST recovery cannot be live-verified here | Run on a host where REST works (user to confirm), or accept archive-only history. **Decision needed from user** |
| Funding/OI history REST-only | Backtests may lack funding costs | Mark as a data limitation; never estimate |
| Historical order books only from 2023-01-18 and are large | Microstructure backtests limited | Ablation compares with/without; report coverage |
| BTC dominance source | Phase 4 | Choose a reliable public source (decision later) |
| News sources and terms of use | Phase 6 | Official calendars/RSS; respect terms |
| AI provider and cost | Phase 7 | Decision + credential needed before Phase 7 |
| Margin cap vs risk % interaction | Actual risk is usually well below 5% | Documented in RISK_SPECIFICATION.md §3; no change made |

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
