# DATA DICTIONARY

Source of truth: `src/btcbot/contracts/`. All contracts are frozen and reject unknown fields.

**Conventions (implemented and enforced):**
- **Timestamps:** timezone-aware, normalised to UTC. Naive datetimes and raw epoch ints
  are rejected.
- **Money, prices, quantities:** `Decimal`. Floats are rejected; Bybit's decimal strings
  are accepted. NaN and Infinity are rejected.
- **Scores:** float in 0–100. They are analytical quality scores, **not** probabilities.
- **Symbols:** `^[A-Z0-9]{2,30}USDT$`.
- **Timeframe** values equal Bybit intervals: `5`, `15`, `30`, `60`, `240`, `D`.
- **Market data sources:** `bybit.rest`, `bybit.ws` and `bybit.archive` only. There is no
  synthetic source.

## Market (`contracts/market.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| *MarketRecord* (base) | symbol, source, source_ts, ingest_ts | — |
| Candle | timeframe, open_time, open/high/low/close, volume (base), turnover (USDT), confirmed | high ≥ max(o,c); low ≤ min(o,c); open_time on the timeframe grid (UTC); `close_time` = open_time + duration |
| Ticker | last/mark/index price, bid1/ask1 price+size, 24h stats, funding_rate, next_funding_time, open_interest | bid1 < ask1 when both present |
| Instrument | tick_size, qty_step, min/max_order_qty, min_notional, max_leverage, funding_interval_minutes, status, retrieved_at | min ≤ max qty; `is_trading` iff status = "Trading" |
| OrderBookLevel | price, size | size 0 = delete (updates only) |
| OrderBookSnapshot | depth, update_id (u), sequence (seq), bids, asks | bids strictly desc; asks strictly asc; no zero sizes; not crossed or locked |
| OrderBookUpdate | update_id, sequence, bids, asks | — |
| PublicTrade | trade_id, price, size, taker_side, is_block_trade | — |
| FundingRate | funding_rate (signed), funding_time | — |
| OpenInterest | open_interest, interval | — |

## Events (`contracts/events.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| NewsEvent | event_id, dedup_key, original_report_id, source_name/url/tier, category, published_at, event_at, retrieved_at, affected_assets, verification_status, corroborating_event_ids, reliability, expected_impact | **No direction field.** Social-media tier cannot be CONFIRMED without corroboration. A repeat cannot corroborate its own original |

Source tiers: 1 government · 2 central bank/regulator · 3 official exchange ·
4 official project · 5 established financial news · 6 crypto news · 9 social media.

## Analysis (`contracts/analysis.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| MarketRegime | symbol, timeframe, as_of, primary, secondary, features, reasons | ≥1 reason |
| SwingPoint | kind, price, pivot_open_time, confirmed_at, label | confirmed_at > pivot_open_time; label ∈ HH/HL/LH/LL/EQH/EQL |
| StructureEvent | type (BOS/CHOCH), direction, level, detected_at | — |
| MarketStructure | as_of, swings, events, trend_bias, support/resistance | **no swing or event known after as_of** (lookahead guard) |
| LiquidityLevel | kind, price_low/high, detected_at, directional_context, status, rule_id, invalidation_rule/price, invalidated_at | low ≤ high; invalidated_at set iff INVALIDATED, and not before detection |
| MicrostructureAssessment | state, book_synchronised, quality_score, spread_bps, depth by level count, imbalance [-1,1], cvd, buy_sell_ratio, est_slippage_bps, reasons | unsynchronised ⇒ DATA_UNAVAILABLE or LIQUIDITY_UNSTABLE; DATA_UNAVAILABLE ⇒ no score |
| BTCInfluenceAssessment | target_symbol, direction_evaluated, stance, score, requires_additional_confirmation, btc_shock_detected, correlation, correlation_sample_size, reasons | OPPOSING/HIGH_RISK/shock ⇒ extra confirmation required; UNAVAILABLE ⇔ score None; correlation needs a sample size |

## Committee (`contracts/committee.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| AgentAssessment | agent_role, stage, snapshot_id, direction, score, confidence, evidence, contradictions, missing_data, invalidation, recommendation, veto, prompt_version, model_id, raw_response | only RISK_CONTRARIAN may veto; ≥1 evidence |
| DebateEntry | from_role, to_role, argument, at | — |
| CommitteeDecision | initial/revised assessments, debate, missing_agents, disagreements, component weights and scores, final_score, final_action, risk_veto, rationale | one assessment per role per stage; same snapshot for all; weights sum to 1; any veto ⇒ risk_veto ⇒ NO_TRADE |

## Trading (`contracts/trading.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| StrategySignal | strategy id/version, action, regime, entry, stop, take_profits, invalidation, evidence | NO_TRADE has no levels; LONG/SHORT need levels, invalidation and a valid bracket |
| TradeProposal | direction (LONG/SHORT), order_type, entry, stop, tp1–3, committee/BTC/event scores, microstructure_state, evidence | valid bracket; computed `risk_per_unit` (1R) and `stop_distance_pct` |
| RiskApproval | approved, risk_tier, risk_pct_applied, quantity, notional, leverage, required_margin, risk_amount, est_fees, est_slippage, checks, rejection_reasons, config_fingerprint | approve ⇒ all checks pass, qty > 0, margin = notional/leverage, tier ≠ CRITICAL; reject ⇒ reasons given, qty 0 |
| PaperOrder | execution_mode="paper", side, order_type, quantity, limit_price, reduce_only, status, filled_qty, avg_fill_price, fees | limit_price iff LIMIT; filled ≤ qty; FILLED ⇒ fully filled |
| PaperPosition | execution_mode="paper", direction, state, entry, initial/current stop, tp1–3, initial/open qty, leverage, margin, realised_pnl, fees, funding | **stop never widened**; **open ≤ initial qty**; CLOSED ⇔ closed_at and qty 0 |
| AccountSnapshot | execution_mode="paper", wallet_balance, unrealised_pnl, used/available margin, totals, start_of_day_equity, trading_day, trades_today, open_positions, daily_loss_locked | computed `equity` = wallet + unrealised; computed `daily_pnl` |
| StateTransition | entity_id, from_state, to_state, at, reason, actor | must be in `ALLOWED_TRANSITIONS` |

### Trade state machine (implemented as a table)
```
SCANNING → SETUP_DETECTED → ANALYZING → [AWAITING_PULLBACK →] AWAITING_CONFIRMATION
        → RISK_APPROVAL → ENTRY_PENDING → OPEN → PARTIAL_TP1 → PARTIAL_TP2 → CLOSED
Exits: CANCELLED (before fill), REJECTED (analysis or risk). Terminal: CLOSED, CANCELLED, REJECTED.
OPEN / PARTIAL_TP1 → CLOSED is allowed (stop-out or TP3/manual close).
```

## Research (`contracts/research.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| StageResult | stage, passed, evidence_ref, evaluated_at | — |
| StrategyVersion | strategy_id, semver version, hypothesis, parameters, parameter_hash, status, stage_results, approved_by/at | APPROVED ⇒ all 8 stages passed + approver + time |
| BacktestResult | run/strategy/config/data/code ids, segment, period, balances, gross/net PnL, fees, funding, slippage, trade counts, drawdown, ratios, intrabar_assumption, data_limitations | net = gross − fees − funding − slippage; ending = starting + net |

## Database tables
Designed in ARCHITECTURE.md §10. **Not yet created** (Phase 2+).
