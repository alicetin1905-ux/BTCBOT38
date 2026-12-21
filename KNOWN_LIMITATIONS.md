# KNOWN LIMITATIONS

Current as of Phase 2 (2026-12-21). Only implemented behaviour is described as working.

## Scope
- Implemented: contracts, config, a health/config API, guard tests, and the **market data
  layer** (SQLite storage, Bybit public REST/WS clients, archive candles, quality checks, live
  service, CLI). There is **no** analysis, strategy, AI committee, risk engine, paper
  execution, trade persistence, backtester, dashboard or reporting yet.
- The system makes no trading decisions, and no profitability is claimed or implied.

## Data access
- **Bybit REST (`api.bybit.com`, `api.bytick.com`) returns HTTP 403 (CloudFront geo-block)
  from the cloud development environment.** The public WebSocket and Bybit's public
  archives work there. REST availability depends on the host's country and must be checked
  wherever the system is deployed. Bybit restricts service in some jurisdictions; it is the
  user's responsibility to confirm access is permitted where they run it.
- Funding-rate and open-interest **history** are REST-only. Where REST is blocked, they are
  unavailable and will not be estimated.
- Historical order books exist only from 2023-01-18 (BTCUSDT archive). Earlier periods
  have no microstructure data.
- **Operating decision (D-028): the system runs on archive + public WS data.** These REST
  functions are **implemented and tested against Bybit's documented formats but not
  verified live**, and are unavailable in operation unless REST is reachable: instrument discovery and metadata
  change detection, REST klines, funding / open-interest / long-short history, and REST gap
  recovery.
- Archive candles match Bybit's klines exactly on the days and symbols checked (D-019). Not
  verified: what Bybit's klines show during exchange halts, maintenance or delisting. In those
  windows the archive path would emit flat zero-volume bars, which Bybit may not.
- On a symbol's first listed day (no earlier trade exists) the leading bars before the first
  trade are skipped, with a GAP event.
- A backfill whose first day has no stored bar before it downloads the previous day's file
  too, only to learn the last price before midnight (one extra 70–90 MB for BTCUSDT).
- Archive backfill costs ≈ 70–90 MB and ≈ 15 s per BTCUSDT day (≈ 30 GB, ≈ 1.5 h per year).

## Live data (Phase 2)
- Order book: only the **last snapshot** per symbol is kept. Deltas are parsed and validated
  but not applied, so there is no maintained local book, no sequence-gap recovery and no
  depth metrics until Phase 5. Order books and public trades are not stored.
- Gaps caused by a WS outage are **detected** (GAP event on the next confirmed bar) but not
  filled automatically. Filling is manual (`backfill-rest` where REST works, or
  `backfill-archive` once the UTC day is complete). Scheduling belongs to the orchestrator.
- `entries_allowed()` exists on the live service, but nothing consumes it yet: the watchdog
  and risk engine come in later phases.
- Stored bars are never overwritten (D-018). If stored data must be replaced after a verified
  correction, it has to be deleted by hand and re-ingested. There is no purge command.

## Modelling assumptions (flagged)
- Fee defaults (taker 0.055%, maker 0.020%) are assumptions to verify (D-011).
- Pullback range 0.15–0.60% is an unvalidated initial setting (D-012).
- Liquidation will be an approximation, not Bybit's exact tiered calculation
  (RISK_SPECIFICATION.md §8).
- Committee scores and confidence are **not probabilities** until calibrated (Phase 11).

- Instrument specifications (tick size, qty step, min/max qty, max leverage) are REST-only
  and therefore unavailable. The Phase 9 Risk Engine needs them; how to source them is an
  open decision (D-029). They will never be guessed.

## Risk configuration interaction
- With 20% max margin and 5x max leverage, position size is capped at 100% of equity.
  Actual risk per trade equals the stop distance % whenever the stop is tighter than 5%.
  Typical risk will therefore be well below the 5% ceiling (RISK_SPECIFICATION.md §3).
  The user confirmed this is intended (D-013).

## Operational
- API has no authentication. It binds to 127.0.0.1 by default. Do not expose it publicly.
- No Docker image or deployment configuration yet (Phase 12).
- Server clock drift relative to exchange time is **not monitored**. `probe` reports the
  skew only where REST works; `CLOCK_SKEW` events exist but nothing raises them yet.
