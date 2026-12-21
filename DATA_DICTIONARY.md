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
| Instrument | tick_size, qty_step, min/max_order_qty, min_notional (optional: Bybit does not document `minNotionalValue`), max_leverage, funding_interval_minutes, status, retrieved_at | min ≤ max qty; `is_trading` iff status = "Trading" |
| OrderBookLevel | price, size | size 0 = delete (updates only) |
| OrderBookSnapshot | depth, update_id (u), sequence (seq), bids, asks | bids strictly desc; asks strictly asc; no zero sizes; not crossed or locked |
| OrderBookUpdate | update_id, sequence, bids, asks | — |
| PublicTrade | trade_id, price, size, taker_side, is_block_trade | — |
| FundingRate | funding_rate (signed), funding_time | — |
| OpenInterest | open_interest, interval | — |
| LongShortRatio | period (5min…1d), buy_ratio, sell_ratio | each in [0, 1]; buy + sell ≈ 1 (±0.01) |
| DataQualityEvent | kind, severity, detected_at, details, symbol?, timeframe?, stream?, window_start?, window_end? | window_end ≥ window_start |

`QualityIssueKind`: GAP, DUPLICATE, REVISION_CONFLICT (same key, different values; the
original is kept), OUT_OF_ORDER, MISALIGNED, STALE, INVALID_RECORD, DISCONNECT, RECONNECT,
API_ERROR, ACCESS_BLOCKED (HTTP 403), MAINTENANCE, METADATA_CHANGED, CLOCK_SKEW.
`QualitySeverity`: INFO, WARNING, CRITICAL.

### Candle provenance rules (Phase 2)
- Only **confirmed** bars are stored. A REST bar counts as confirmed when
  `open_time + duration ≤ server time`; a WS bar when Bybit sets `confirm=true`.
  Forming bars are kept in memory only.
- `source` records where a bar came from. Stored rows are never overwritten. Reads choose
  per bar in the order `bybit.rest` → `bybit.ws` → `bybit.archive`.
- `bybit.archive` bars are aggregated from Bybit's public trade files; see the archive
  convention in DECISION_LOG.md (D-019).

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
| StructureEvent | type (BOS/CHOCH/EXHAUSTION), direction, level, swing_pivot_time, detected_at, rule_id, invalidation_rule/price, invalidated_at | detected_at > swing_pivot_time; invalidated_at ≥ detected_at. `as_of(t)`: None before detection; invalidation after `t` is removed |
| MarketStructure | as_of, swings, events, trend_bias, support_levels (valid support zone tops), resistance_levels (valid resistance zone bottoms) | **no swing, event or invalidation known after as_of** (lookahead guard) |
| StructureZone | kind (SUPPORT, RESISTANCE, CONSOLIDATION, BREAKOUT, BREAKDOWN, PREVIOUS_DAY_HIGH/LOW), touches ≥ 1, plus the zone fields below | as for LiquidityLevel |
| LiquidityLevel | kind (BSL, SSL, EQUAL_HIGHS/LOWS, LIQUIDITY_POOL, LIQUIDITY_SWEEP, FAIR_VALUE_GAP, ORDER_BLOCK, DISPLACEMENT, PREMIUM/DISCOUNT_ZONE), symbol, timeframe, price_low/high, detected_at, directional_context, status, rule_id, invalidation_rule/price, invalidated_at | low ≤ high; invalidated_at set iff INVALIDATED, and not before detection. `as_of(t)` returns the zone as known at `t` (CONFIRMED if its invalidation came later); `valid_at(t)` |

`directional_context` is the side a zone favours: buy-side liquidity and equal highs are
BULLISH (price is drawn up to them); a sweep of buy-side liquidity is BEARISH; a bullish
FVG / order block / displacement / discount zone is BULLISH.

### Analysis rules (Phase 3; parameters in `[quant]` / `[regime]`, unvalidated, D-033)
Detection and invalidation are stamped with the **close of the bar that caused them**, and
only bars ≤ that bar are used. A data gap invalidates everything still active at the first
bar after the gap and restarts warm-up (D-031). NaN = undefined (D-032).

| Item | Rule |
|---|---|
| SMA / EMA | EMA α = 2/(n+1), seeded with the SMA of the first n values; first valid index n−1 |
| RSI | Wilder; first value at index n; flat → 50; no losses → 100 |
| MACD | EMA(12) − EMA(26); signal EMA(9) of MACD; histogram = MACD − signal |
| ATR | Wilder over true range; first TR = high − low; first valid index n−1. `atr_pct` = ATR / close |
| Bollinger | SMA(20) ± 2 × population std; bandwidth = (upper − lower) / middle; %b NaN for zero width |
| VWAP | Σturnover / Σvolume since 00:00 UTC; NaN until volume > 0, and for a day whose 00:00 bar is missing |
| Relative volume | volume / mean of the previous n bars (current bar excluded) |
| Momentum | close / close[n ago] − 1 |
| Volatility | sample std of the last n log returns |
| Body ratio | abs(close − open) / (high − low); NaN for a zero-range bar |
| Volume acceleration | mean(last n volumes) / mean(previous n) − 1 |
| Swing high (low) | high[i] > each of the L previous highs and ≥ each of the R following highs (mirrored). Confirmed at the close of bar i+R |
| Labels | vs the previous swing of the same kind in the segment: within `equal_tolerance_atr` × ATR → EQH/EQL, else HH/LH (HL/LL). None for the first swing or without ATR |
| BOS / CHoCH | A close beyond the latest unbroken confirmed swing. With the trend (or no trend) → BOS; against it → CHoCH, which flips the trend. Each swing breaks once. Invalidation: a close beyond the latest opposite swing at detection (the protected swing) |
| Exhaustion | A new HH whose RSI at the pivot is ≥ d points below the RSI at the previous swing high (bearish); LL mirrored. Invalidated by a close beyond that extreme |
| Support / resistance | A new swing within `sr_tolerance_atr` × ATR of earlier swings of the same kind (last `sr_swing_lookback`, not already in a zone) forms a zone [min, max] with touches = count; none if it falls inside an active zone. Invalidated by a close beyond the zone by more than the tolerance |
| Consolidation | The last n bars' range ≤ k × ATR, and no active box: box = [lowest low, highest high]. Boxes do not overlap. Invalidated by a close outside |
| Breakout / breakdown | A close above a resistance / box / previous-day high (below support / box / previous-day low). Level = the edge broken. Invalidated by a close back across the level |
| Previous-day high / low | Detected at 00:00 UTC from a complete previous UTC day in the segment. Invalidated by a trade through it, or replaced by the next day's level |
| Intraday high / low | Running UTC-day high / low; undefined for a day whose 00:00 bar is missing |
| BSL / SSL | Each confirmed swing high / low. Invalidated when a later bar trades through it |
| Equal highs / lows | Two consecutive same-kind swings labelled EQH/EQL with no higher high (lower low) between them. Invalidated by a trade through the zone |
| Liquidity pool | A third equal high (low) chained to an active equal-highs (lows) zone |
| Sweep (stop run) | A bar trades through active BSL (SSL) and closes back on the original side. Zone [level, extreme]; one per bar and side. Invalidated by a close beyond the extreme |
| Displacement | Range ≥ k × ATR of the previous bar and body ratio ≥ b. Invalidated by a close beyond its open |
| Fair value gap | Bullish: low[i] > high[i−2], gap ≥ m × ATR, zone [high[i−2], low[i]]; bearish mirrored. Invalidated by a close beyond the far edge |
| Order block | On a BOS/CHoCH at bar b: the last opposite-colour candle j within `order_block_lookback` bars, with a displacement in the break's direction in (j, b]. Zone = candle j's range. Invalidated by a close beyond it |
| Premium / discount | Dealing range = latest swing high and low. Equilibrium = midpoint; premium [eq, high], discount [low, eq]. Invalidated by a close outside the range, or replaced by a new range |
| Regime | Primary: BULL_TREND if structure trend bullish AND close > EMA slow AND EMA fast > EMA slow AND momentum > 0; BEAR mirrored; else RANGE. Secondary: HIGH/LOW_VOLATILITY (mid-rank ATR% percentile over `volatility_lookback` bars), VOLATILITY_EXPANSION/CONTRACTION (bandwidth vs `bandwidth_lag` bars ago), TREND_EXHAUSTION (valid exhaustion within `exhaustion_window` bars). No regime during warm-up |
| MicrostructureAssessment | state, book_synchronised, quality_score, spread_bps, depth by level count, imbalance [-1,1], cvd, buy_sell_ratio, est_slippage_bps, reasons | unsynchronised ⇒ DATA_UNAVAILABLE or LIQUIDITY_UNSTABLE; DATA_UNAVAILABLE ⇒ no score |
| BTCInfluenceAssessment | target_symbol, direction_evaluated, stance, score, requires_additional_confirmation, btc_shock_detected, correlation, correlation_sample_size, reject_recommended, features, unavailable_inputs, reasons | OPPOSING/HIGH_RISK/UNAVAILABLE/shock ⇒ extra confirmation required; UNAVAILABLE ⇔ score None; reject_recommended only for OPPOSING/HIGH_RISK; features finite; correlation needs a sample size. **No approval, size or leverage field** |

### BTC influence rules (Phase 4; parameters in `[btc_influence]`, unvalidated, D-033)
| Item | Rule |
|---|---|
| Synchronisation | Join on identical `open_time`. A return needs the bar and the bar before it in both series. Windows are bounded in time |
| BTC bias ∈ [−1, 1] | 0.30 × 4H structure + 0.25 × 4H regime + 0.25 × 1H structure + 0.20 × 15M momentum, where momentum = clip(ln(1 + momentum) / (volatility × √n) / 2, −1, 1) |
| Alignment | +bias for LONG, −bias for SHORT |
| Coupling | BTCUSDT: 1. Others: clip(ρ, 0, 1), ρ = correlation of synchronised 1H log returns over 168 h, ≥ 72 samples. ρ unknown: 1 if alignment < 0, else 0 |
| Score | 50 + 50 × alignment × coupling. 50 = neutral. It is **not a probability** |
| Stance | UNAVAILABLE (BTC data missing, stale or unwarmed) → HIGH_RISK (active shock) → SUPPORTIVE ≥ 60 → OPPOSING ≤ 40 → NEUTRAL |
| Rejection recommended | OPPOSING or HIGH_RISK with score ≤ 25, or an active shock against the direction |
| Shock (BTC 5M) | Rapid move: 3-bar log move ≥ 4 × σ × √3, σ from the 288 returns before the move. Or ≥ 2 of: relative volume ≥ 4; ATR ≥ 1.8 × ATR 12 bars ago; 1H CHoCH in the last 2 h. Active for 6 more bars after the last trigger |
| Reported, not scored | Beta, relative strength (24 h), relative volume, relative volatility, ETH/BTC change and EMA trend (synthetic ETHUSDT / BTCUSDT) |
| Always listed as unavailable | BTC dominance (D-036), sector strength, liquidations and liquidity deterioration (Phase 5) |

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
SQLite in WAL mode (`storage/db.py`). Migrations live in `storage/migrations/NNNN_*.sql`, are
applied atomically and recorded in `schema_migrations`. A database containing an unknown
(newer) migration is refused. Decimals are TEXT for exact round-trip; times are INTEGER UTC
epoch milliseconds. The full design for later phases is in ARCHITECTURE.md §10.

**Created (migration 0001, Phase 2):**
| Table | Primary key | Columns |
|---|---|---|
| `schema_migrations` | version | name, applied_at_ms |
| `candles` | symbol, timeframe, source, open_time_ms | open, high, low, close, volume, turnover, source_ts_ms, ingest_ts_ms |
| `instruments` | symbol, retrieved_at_ms | payload (Instrument JSON); one row per discovery run, so metadata history is kept |
| `funding_rates` | symbol, funding_time_ms | funding_rate, source, source_ts_ms, ingest_ts_ms |
| `open_interest` | symbol, interval, ts_ms | open_interest, source, ingest_ts_ms |
| `long_short_ratio` | symbol, period, ts_ms | buy_ratio, sell_ratio, source, ingest_ts_ms |
| `data_quality_events` | id (autoincrement) | kind, severity, detected_at_ms (indexed), symbol, timeframe, stream, window_start_ms, window_end_ms, details |

Order books and public trades are **not** stored in Phase 2 (Phase 5).
