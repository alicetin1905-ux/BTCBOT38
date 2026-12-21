# KNOWN LIMITATIONS

Current as of Phase 1 (2026-12-21). Only implemented behaviour is described as working.

## Scope
- Only foundations exist: contracts, config, a health/config API and guard tests. There is
  **no** market data ingestion, analysis, strategy, AI committee, risk engine, paper
  execution, persistence, backtester, dashboard or reporting yet.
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
- Candles aggregated from archived trades may differ slightly from exchange klines. They
  will be cross-checked in Phase 2 where REST is reachable.

## Modelling assumptions (flagged)
- Fee defaults (taker 0.055%, maker 0.020%) are assumptions to verify (D-011).
- Pullback range 0.15–0.60% is an unvalidated initial setting (D-012).
- Liquidation will be an approximation, not Bybit's exact tiered calculation
  (RISK_SPECIFICATION.md §8).
- Committee scores and confidence are **not probabilities** until calibrated (Phase 11).

## Risk configuration interaction
- With 20% max margin and 5x max leverage, position size is capped at 100% of equity.
  Actual risk per trade equals the stop distance % whenever the stop is tighter than 5%.
  Typical risk will therefore be well below the 5% ceiling (RISK_SPECIFICATION.md §3).

## Operational
- API has no authentication. It binds to 127.0.0.1 by default. Do not expose it publicly.
- No Docker image or deployment configuration yet (Phase 12).
- Server clock drift relative to exchange time is not yet monitored (Phase 2 watchdog).
