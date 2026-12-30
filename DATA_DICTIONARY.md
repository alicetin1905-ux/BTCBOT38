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
- **Market data sources:** `bybit.rest`, `bybit.ws`, `bybit.archive` and
  `bybit.monthly` only. There is no synthetic source.

## Market (`contracts/market.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| *MarketRecord* (base) | symbol, source, source_ts, ingest_ts | — |
| Candle | timeframe, open_time, open/high/low/close, volume (base), turnover (USDT; empty = unknown), confirmed | high ≥ max(o,c); low ≤ min(o,c); open_time on the timeframe grid (UTC); `close_time` = open_time + duration |
| Ticker | last/mark/index price, bid1/ask1 price+size, 24h stats, funding_rate, next_funding_time, open_interest | bid1 < ask1 when both present |
| Instrument | tick_size, qty_step, min/max_order_qty, min_notional (optional: Bybit does not document `minNotionalValue`), max_leverage, funding_interval_minutes, status, retrieved_at | min ≤ max qty; `is_trading` iff status = "Trading" |
| OrderBookLevel | price, size | size 0 = delete (updates only) |
| OrderBookSnapshot | depth, update_id (u), sequence (seq), bids, asks | bids strictly desc; asks strictly asc; no zero sizes; not crossed or locked |
| OrderBookUpdate | update_id, sequence, bids, asks | — |
| PublicTrade | trade_id, price, size, taker_side, is_block_trade | — |
| LiquidationEvent | liquidated_side, size, bankruptcy_price | BUY = a **long** position was liquidated. The price is the bankruptcy price, not a fill price |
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
  per bar in the order `bybit.rest` → `bybit.ws` → `bybit.archive` → `bybit.monthly`.
- `bybit.archive` bars are aggregated from Bybit's public trade files; see the archive
  convention in DECISION_LOG.md (D-019).
- `bybit.monthly` bars (Phase 10, D-094) come from Bybit's monthly 5M export. Its times are UTC+3 and are
  converted. It has no turnover, which stays empty; VWAP is then not calculated for that day. The last
  bar of a file can be unfinished and is not stored.

## Events (`contracts/events.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| NewsEvent | event_id, dedup_key, original_report_id, source_name/url/tier, category, published_at, event_at, retrieved_at, affected_assets, verification_status, corroborating_event_ids, reliability, expected_impact | **No direction field.** Social-media tier cannot be CONFIRMED without corroboration. A repeat cannot corroborate its own original |

| EventReport | source_id, item_id, revision, owner, source_tier, source_url, title, summary, attributed_to, category, macro_kind, published_at, retrieved_at, event_at, event_end_at, cancelled, affected_assets, affected_venues, speculative, expected_impact, incident_state | One publication as retrieved. published_at at most 5 min after retrieved_at. event_end_at needs event_at. Scheduled macro needs a time and a kind |
| NewsEvent (added) | macro_kind, event_end_at, incident_state, affected_venues, report_keys, independent_origins | The story as known at one moment |
| SourceFetch / SourceHealth | at, ok, items, rejected, coverage_until, retry_at / state (OK, STALE, FAILING, NEVER_FETCHED) | Health is derived from the fetch log |
| MarketConditions | volatility_ratio, spread_ratio, depth_ratio | Relative to normal (1.0). None = not measured, never "calm" |
| EventRiskAssessment | symbol, as_of, score 0–100, restriction, data_restricted, execution_restricted, contributions, next_block_at, unavailable, reasons; `entries_allowed` | Never weaker than a contribution. Unknown inputs are never NONE. A venue outage is always NO_TRADE |
| EventRelease | event_id, released_at, reason | — |
| EventReaction | event_at, known_at, return_pct, max_move_pct, volatility_ratio, expected_volatility_ratio, expected_from_samples, spread_ratio, depth_ratio, unavailable | known_at after event_at. The past return is a measurement, not a forecast |

`affected_assets` holds universe symbols, or `MARKET` for the whole market. Percentages in
`EventReaction` are in percent; ratios are after / before.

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
| MicrostructureAssessment | state, book_synchronised, quality_score, mid_price, spread_bps, depth by level count, imbalance [-1,1], cvd, buy_sell_ratio, est_slippage_bps, notional_usdt, execution (BUY, SELL), walls, reject_recommended, features, unavailable_inputs, reasons | unsynchronised ⇒ DATA_UNAVAILABLE or LIQUIDITY_UNSTABLE and no book metrics; DATA_UNAVAILABLE ⇒ no score; LIQUIDITY_UNSTABLE ⇒ reject_recommended. **No approval, size or leverage field** |
| ExecutionQuality | side, notional_usdt, complete, levels_used, average_price, spread_cost / slippage / impact / total_cost (bps), depth_share, adequate, reasons | cost figures ⇔ fully fillable; incomplete ⇒ not adequate |
| LiquidityWall | side, price, notional_usdt, multiple_of_median, distance_bps, age_seconds, status | — |
| EntryConfirmation | setup (BREAKOUT / PULLBACK), direction, breakout_level, verdict, score, components, microstructure_state, unavailable_inputs, reasons | UNAVAILABLE ⇔ no score, and names the missing inputs; unavailable or unstable microstructure can never be CONFIRMED |
| LiveStress | liquidity_deteriorating, liquidation_spike, long / short liquidations (USDT), reasons | None = unavailable, which is not "calm" |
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
| Live shock inputs (Phase 5) | A BTC liquidation spike and an unstable BTC order book each count as one supporting factor at the latest bar. They can add a shock, never remove one. Input older than 1 minute is ignored |
| Always listed as unavailable | BTC dominance (D-036), sector strength. Without current live input also liquidations and liquidity deterioration (so on all history) |

### Microstructure rules (Phase 5; parameters in `[microstructure]`, unvalidated, D-033)
Windows use the arrival time. "Median" is over the kept book history (300 s, sampled every 0.5 s).
| Item | Rule |
|---|---|
| Synchronised | Snapshot, then every delta with update id + 1, a rising sequence, no unknown deletes, no more levels than the depth, not crossed, no empty side. Otherwise the book is cleared until a new snapshot |
| Usable book | Synchronised, last update ≤ 10 s ago, exchange timestamp within 5 s of arrival |
| Spread, slippage, impact, cost | All in bps of the mid. Spread = best ask − best bid. Slippage = average fill vs best price. Impact = worst price reached vs best price. Total cost = average fill vs mid. Fees excluded |
| Depth, imbalance | USDT over the top 5 / 10 / 20; (bid − ask) / (bid + ask) |
| Depth share | Size / depth within `max_slippage_bps` of the best price (at least the best 5 levels) |
| Execution adequate | BUY **and** SELL: fully fillable; spread ≤ 5, slippage ≤ 5, total cost ≤ 8 bps; depth share ≤ 10% |
| Flow windows | Short 60 s, long 300 s. Defined only when fully covered. Block trades and duplicate ids excluded |
| CVD, delta | Σ buy − Σ sell in USDT; delta = CVD / total, in [−1, 1]. `cvd` is the long window; `session_cvd_usdt` runs since the last hole |
| Acceleration | Short-window volume rate / rate of the rest of the long window |
| Exhaustion | Absorption: \|delta\| ≥ 0.40 over 300 s while price moved < 3 bps that way. Fading: a ≥ 3 bps move with \|delta\| ≥ 0.40, then flow at ≤ half the rate or reversed |
| Wall | Level ≥ max(10 × median level, 5% of visible depth) within 50 bps. PERSISTENT from 30 s. Gone after losing 70% of its peak. CONSUMED if trades explain ≥ half of the loss, else CANCELLED (rapid ≤ 5 s). REPLENISHED (same price) or MIGRATED (±25% size, other price) within 3 s |
| Suspicious | ≥ 60 rapid cancels per side in 300 s that neither refilled nor moved. A description, **not proof of spoofing** |
| Unstable | Spread ≥ 4 × median and ≥ 1 bps, or depth within 5 bps < 30% of its median on a side. Holds for 10 s |
| Pressure, state | 0.4 × mean imbalance (top 10, 30 s) + 0.6 × delta (60 s). ≥ +0.25 BUY_PRESSURE, ≤ −0.25 SELL_PRESSURE, else BALANCED |
| Quality score | 25 points each for spread, slippage and depth-share room under their limits, and stability. Says nothing about direction and is **not a probability** |
| Entry confirmation | Inputs 0–1: displacement (body / 1.5 ATR), relative volume (1 → 0, 2 → 1), imbalance, aggressive flow, CVD (each (1 ± x) / 2, at most 0.5 when exhausted), spread, stability (at most 0.5 when suspicious), pullback quality (pullbacks only), execution cost. Weighted to 0–100 |
| Verdict | REJECTED (unstable or inadequate execution) → UNAVAILABLE (any input missing) → CONFIRMED (score ≥ 60, pressure leans in the trade direction, setup intact) → NOT_CONFIRMED |
| Pullback quality | 1 at 0.30% retracement, 0.5 at 0.15% / 0.60%, 0 outside; reduced by up to half when pullback volume reaches breakout volume |
| Liquidation spike | ≥ 1,000,000 USDT and ≥ 5% of the USDT traded in 300 s, valued at bankruptcy prices |

## Committee (`contracts/committee.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| MarketSnapshot | snapshot_id, symbol, as_of, payload (canonical JSON), permitted, blockers, candidates | id = SHA-256 of the content; candidates for the same symbol, not from the future, one per strategy |
| AiCall | stage, role, attempt, provider, model_id, request_id, text_ids, reserved_usd, cost_usd, tokens, status, raw_text, detail | cost and finish time if and only if settled |
| AgentAssessment | agent_role, stage, snapshot_id, direction, score, confidence, evidence, rejected_evidence, contradictions, missing_data, invalidation, recommendation, veto, veto_reason, prompt_version, model_id, raw_response | only RISK_CONTRARIAN may veto; ≥1 evidence |
| DebateEntry | from_role, to_role, argument, evidence, rejected_evidence, at | — |
| CommitteeDecision | outcome, research, initial/revised assessments, debate, missing_agents, disagreements, blockers, component weights and scores, thresholds, final_score, recommended_action, strategy_id, final_action, risk_veto, rationale, cost_usd | one assessment per role per stage; same snapshot for all; weights sum to 1; score = weighted support; any veto ⇒ NO_TRADE; LONG/SHORT only with all five agents twice, no blocker, not research, score ≥ threshold, a strategy, and the Head Trader's own direction |

### Committee rules (Phase 7; parameters in `[committee]`)
| Item | Rule |
|---|---|
| Component support | The agent's score if its last direction equals the Head Trader's, else 0 |
| Final score | 25% trend, 25% liquidity/SMC, 20% momentum/volume, 15% Head Trader, 15% risk. No score if the Head Trader recommends no trade |
| Outcome | CANDIDATE, BELOW_THRESHOLD, NO_TRADE, VETOED, BLOCKED, INCOMPLETE, UNAVAILABLE. Only CANDIDATE has a direction |
| Evidence match | Path exists, value equal, or rounded by the agent (within half of its last digit and 2%) |
| Usable answer | Finished normally, exact format, ≥ 2 different matching evidence items, an invalidation for LONG/SHORT, a reason for a veto |
| Snapshot blockers | A timeframe missing or stale, no direction left by BTC influence, entries blocked by events, no live order book or its rejection, no strategy candidate, older than 120 s |
| Budget | `reserved_usd` = (prompt bytes + 4,000) × dearest input price + longest answer. Booked before sending |

## Trading (`contracts/trading.py`)
| Contract | Key fields | Invariants |
|---|---|---|
| StrategySignal | strategy id/version, snapshot_id, action, regime, setup_id, entry, stop, take_profits, invalidation, risk, without, evidence | NO_TRADE has no levels; LONG/SHORT need a stop, three targets or none, invalidation, setup, regime, risk and a valid bracket. No targets: only the stop ends the trade. `without` names switched-off checks |
| SignalRisk | stop distance (price, %, ATR), round-trip cost (bps, R), reward_to_risk, room_r | stop distance = distance between entry and stop. No size and no money |
| TradeProposal | setup_id, without, direction (LONG/SHORT), order_type, entry, stop, three targets or none, committee/BTC/event scores, microstructure_state, evidence | valid bracket; computed `risk_per_unit` (1R) and `stop_distance_pct` |
| RiskApproval | approved, risk_tier, risk_pct_applied, quantity, notional, leverage, required_margin, risk_amount, risk_budget, max_margin, max_notional, limited_by, waived, est_fees, est_slippage, checks, rejection_reasons, config_fingerprint | approve ⇒ all checks pass, qty > 0, nothing above its own limits, margin = notional/leverage, tier ≠ CRITICAL; reject ⇒ reasons given, qty 0 |
| PaperOrder | execution_mode="paper", side, order_type, quantity, limit_price, reduce_only, purpose, status, expires_at, reason, filled_qty, avg_fill_price, fees | limit_price iff LIMIT; reduce_only iff not an entry; filled ≤ qty; FILLED ⇒ fully filled |
| PaperPosition | execution_mode="paper", direction, state, entry, initial/current stop, three targets or none, initial/open qty, leverage, margin, realised_pnl, fees, funding, slippage, risk_at_entry, missing_funding, data_gaps | **stop never widened**; **open ≤ initial qty**; CLOSED ⇔ closed_at and qty 0 |
| AccountSnapshot | execution_mode="paper", wallet_balance, unrealised_pnl, used/available margin, totals, start_of_day_equity, trading_day, trades_today, open_positions, daily_loss_locked | wallet = start + realised − fees − funding; computed `equity` = wallet + unrealised; computed `daily_pnl` |
| StateTransition | entity_id, from_state, to_state, at, reason, actor | must be in `ALLOWED_TRANSITIONS` |

### Paper execution (`contracts/paper.py`, Phase 9)
| Contract | Key fields | Invariants |
|---|---|---|
| MarketStep | symbol, start, end, open, high, low, close, volume, slippage_bps | ends after it starts; high and low bound the rest. A closed bar or a few seconds of trades |
| Fill | order, position, purpose, reference_price, price, quantity, fee, maker, slippage | — |
| LedgerEntry | entry_id (unique), trading_day, kind (START, PNL, FEE, FUNDING), amount | a fee is never received; every movement after the start belongs to a position |
| DailyRiskState | trading_day (Brussels), start_of_day_equity, trades, locked_at, lock_reason | the database refuses to unlock, lower or delete it |
| PortfolioRisk | long, short and net notional, used margin, open risk, loss budget left, largest share, stress up and down, correlations | unknown beta gives no stress figure |
| AccountKind | PAPER, STUDY | fixed per database |

### Trade state machine (table in `contracts/trading.py`, conditions in `state/machine.py`)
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
| BacktestTrade | One closed trade: signal, entry, stop, exits, costs, equity before, risk tier, what limited the size, unknown funding moments, missing candles | net = gross − costs; opened ≥ signal; closed ≥ opened |
| EquityPoint | day (UTC), equity at the end of it, largest drawdown during it | — |
| Sample | trades, average R, 95% interval | — |
| StageVerdict | stage, outcome (PASS, FAIL, INCONCLUSIVE, NOT_RUN), reason | — |
| Fold, WalkForward | Windows of a walk-forward test, the chosen parameters, all test windows together | training before validation before test |
| MonteCarloSummary | runs, drawdowns, probability of ruin and of a loss, final balance | — |
| StrategyStudy | Standard result, dearer costs, limit entry, adverse funding, regimes, neighbours, walk-forward, overfitting, verdicts | — |
| Coverage | First and last bar, number, missing, longest gap, sources, funding rates | — |
| BacktestRun | Coins, period, start of the final test period, coverage, four studies, one account with all, limitations | — |
| HoldoutUse | One look at the final test period, with earlier uses, result and verdict | — |

## Supervision, memory and experiments (Phase 11)
| Contract | Key fields | Invariants |
|---|---|---|
| SupervisorReview | proposal, decision, snapshot, symbol, direction, findings per area, verdict, least_tier, max_slippage_bps, ai_model | every area once; verdict = the strictest finding; a lower tier only with a REDUCE_RISK finding; a slippage limit only with a condition. No field can ask for more risk |
| DecisionRecord | source, subject, kind (TRADE, REJECTED, NO_TRADE), levels, stopped_by (COMMITTEE, TRADING_LOOP, SUPERVISOR, RISK_ENGINE), reasons, disagreements, waived, committee_score, features, facts, versions | id = SHA-256 of the content; **no fact dated after the decision**; a refusal says who and why; levels complete and consistent |
| Fact | name, as_of, payload (JSON as stored then) | — |
| SetupFeatures | regime, 4H trend, RSI, relative volume, ATR %, BTC score, spread, room, stop in ATR | unknown is empty, never 0 |
| Outcome | record, alternative (empty = the account itself), known_at, filled, net_r | known after the decision; not filled = 0 R |
| Analogues | asked strategy, version, direction, regime; found, candidates, average, interval, win rate, sources, limitations | figures only with a sufficient sample; always limitations |
| Calibration | trades, bins with interval, Brier score, log loss, status | `probability()` gives nothing unless CALIBRATED |
| Lesson | alternative, trades, difference with interval, verdict | — |
| ChangeProposal | author, strategy, base version, kind, hypothesis, changes, coins to leave out, evidence | hypothesis of at least 20 characters; changes only for PARAMETER, coins only for UNIVERSE |
| Experiment, ExperimentResult | attempt, candidate version, parameter hash, coins, period, confidence; run, conclusion, verdicts | attempt ≥ 2: the original version was the first look |

### Memory rules (parameters in `[memory]`, unvalidated, D-033)
| Item | Rule |
|---|---|
| Alternatives | As signalled; wait for 0.25 R or 0.5 R better (12 bars); one more 5M close in the direction (3 bars); stop at 0.75 or 1.5 times the distance; targets at 1 / 1.5 / 2 or 2 / 4 / 6 R; the opposite direction; no trade. Each is measured in R of its own stop |
| Unknown result | A missing candle, or a trade that is still open: nothing is stored |
| One setup | Counts once per version, coin and setup: the first time, from the paper account if it is there |
| Similar | Same strategy version, direction, regime and 4H trend; at least 4 shared figures; average difference at most 1 standard deviation; the 100 nearest; at least 30 for an average |
| Lesson | At least 100 pairs; interval by whole weeks, stricter because nine alternatives are compared |
| Calibrated | At least 200 scored results, at least two groups, average difference at most 5 points, better than the average win rate, and every group within its own interval |

## Running system and reports (`contracts/operations.py`, Phase 12)
| Contract | Rules |
|---|---|
| `Heartbeat` | A running part, its start and its counters. Silence means that it does not run |
| `MarketSample` | One coin at the start of a minute. Not received is empty, never an old value |
| `StrategyNote` | What one strategy said; a signal if and only if it saw a trade |
| `CoinScan` | All strategies on one coin at one moment: a snapshot or an error. Only an approved strategy can be a candidate |
| `CandidateOutcome` | Where a candidate of the trading loop ended: NOT_ASKED, UNANSWERED, COMMITTEE, REFUSED, PLACED or ERROR, with at least one reason. After COMMITTEE, REFUSED or PLACED the same setup is not offered again |
| `HealthCheck`, `SystemHealth` | OK, WARNING, FAILED or UNKNOWN. A required check that is FAILED or UNKNOWN blocks new entries |
| `ReportSection` | State COMPLETE, PARTIAL, NOTHING (looked, nothing there) or MISSING (not measured), and a basis: PAPER, OBSERVED, SIMULATION or HYPOTHETICAL |
| `PeriodReport` | A period in Brussels time with its sections; `final` only after it ended |

## Tournament (`contracts/tournament.py`)
All results are in R: profit or loss divided by the distance from the fill to the first stop.
| Contract | Key fields | Invariants |
|---|---|---|
| SignalTrade | strategy, setup_id, snapshot_id, regime, times, entry, fill, stop, targets, exits, gross / fees / slippage / funding / net, missing_funding | net = gross − fees − slippage − funding; closed ⇔ all parts have an exit |
| Performance | trades, sufficient, net and average R, interval, win rate, profit factor, drawdown, Sharpe and Sortino per trade, Calmar, profitable months, notes | a figure that cannot be calculated is empty, never 0 |
| Ablation | module, verdict, difference with interval | HELPS / HARMS only if the interval excludes zero |
| StrategyResult | rank, evaluations, signals, not_filled, errors, refusals, overall, by_regime, ablations | a rank only with a sufficient sample |
| TournamentRun | run_id, code and config ids, period, data digest, switched-off checks, costs, results, limitations | has no pass or fail and no validation stage: it cannot be evidence (D-077) |
| ValidationRun | run_id, stage, strategy, parameter_hash, passed | stage is one of the 8 validation stages |

### Strategy rules (Phase 8; parameters in `[strategies]` and `[pullback]`, unvalidated, D-033)
| Item | Rule |
|---|---|
| Pullback | LONG: (highest high − turning price) / highest high; the turning price is the lowest low after the bar of that high. SHORT mirrored. Allowed 0.15–0.60%, narrowed to 0.5–3 × ATR of 5M |
| 5M confirmation | Last bar closes in the trade direction, body ≥ 50% of the bar, beyond the previous bar. If BTC asks for more: also volume ≥ 1.5 × normal |
| A Breakout | 15M close beyond the previous day's extreme, or an intraday one that stood ≥ 60 minutes; volume ≥ 1.5; body ≥ 0.5 ATR; momentum not deteriorating; pullback that never closes back through the level |
| B Trend | 1H structure, 1H and 30M averages and the long 1H average aligned; 1H RSI 45–75; 30M touches the fast average and closes back; 15M MACD histogram turns |
| C Sweep | 30M bar trades through equal highs or lows and closes back ≥ 50%; then a 15M displacement and a 15M break of structure; entry ≤ 1.5 ATR from the level |
| D Momentum | 15M close out of a consolidation; 1H trend aligned; volume ≥ 1.5; body ≥ 0.5 ATR; bandwidth expands; entry ≤ 1 ATR from the edge |
| Stop | Behind the structure (and behind a valid order block around it for A, B and C) plus 0.25 ATR; 0.5–4 ATR from the entry |
| Refused | Round trip above 0.30 R; less than 1.5 R room to the next opposing 1H or 30M level |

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

**Created (migration 0002, Phase 6):**
| Table | Primary key | Columns |
|---|---|---|
| `event_reports` | source_id, item_id, revision | retrieved_at_ms (indexed), content_hash, payload (EventReport JSON). An edit adds a revision; a changed publication time alone does not |
| `event_fetches` | id (autoincrement) | source_id, at_ms, ok, items, rejected, coverage_from_ms (migration 0003), coverage_until_ms, retry_at_ms, detail |
| `event_releases` | event_id, released_at_ms | reason |
| `event_reactions` | event_id, symbol | known_at_ms, payload (EventReaction JSON) |

**Created (migration 0004, Phase 7):**
| Table | Primary key | Columns |
|---|---|---|
| `committee_snapshots` | snapshot_id | symbol, as_of_ms, payload (MarketSnapshot JSON) |
| `ai_texts` | text_id (SHA-256) | body: instructions, snapshot text, question, format and settings, each stored once |
| `ai_calls` | call_id | decision_id, symbol, started_at_ms, month (UTC), status, charged_nusd (billionths of a dollar, rounded up), payload (AiCall JSON) |
| `committee_decisions` | decision_id | snapshot_id, symbol, completed_at_ms, outcome, config (settings used), payload (CommitteeDecision JSON) |

**Created (migration 0005, Phase 8):** triggers refuse every change, and removal from the first three.
| Table | Primary key | Columns |
|---|---|---|
| `strategy_versions` | strategy_id, version | parameter_hash, created_at_ms, payload (hypothesis, all parameters) |
| `validation_runs` | run_id | stage, strategy_id, version, finished_at_ms, payload (ValidationRun JSON) |
| `strategy_status` | seq (autoincrement) | strategy_id, version, status, at_ms, by_whom, reason. The newest row counts |
| `tournament_runs` | run_id | created_at_ms, payload (TournamentRun JSON) |
| `tournament_trades` | run_id, strategy_id, seq | payload (SignalTrade JSON) |

**Created (migration 0006, Phase 9):** triggers refuse to change or remove proposals, approvals,
transitions, fills and ledger entries.
| Table | Primary key | Columns |
|---|---|---|
| `paper_account` | id (always 1) | kind, created_at_ms, version (rises with every change), last_equity, last_at_ms |
| `trade_proposals` | proposal_id | strategy_id, setup_id, symbol, created_at_ms, payload (TradeProposal JSON) |
| `risk_approvals` | proposal_id | approved, decided_at_ms, payload: RiskApproval plus tier reasons, account, exposure and instrument |
| `trade_states` | entity_id | state, symbol, strategy_id, setup_id, entered, changed_ms. Unique: one entry per setup, one live trade per coin |
| `state_transitions` | seq (autoincrement) | entity_id, from_state, to_state, at_ms, actor, reason |
| `paper_orders`, `paper_positions` | order_id; position_id | status or state, payload (JSON) |
| `paper_fills` | seq; unique fill_id | position_id, at_ms, payload (Fill JSON) |
| `account_ledger` | seq; unique entry_id | at_ms, trading_day, kind, amount, position_id |
| `daily_risk_state` | trading_day | start_of_day_equity, trades, locked_at_ms, lock_reason |
| `paper_marks` | symbol | price, at_ms: the last known price, to value positions after a restart |

Migration `0007_backtests.sql` (Phase 10). Triggers refuse any change or removal.
| Table | Primary key | Columns |
|---|---|---|
| `backtest_runs` | run_id | created_at_ms, payload (BacktestRun JSON) |
| `backtest_trades` | run_id, account, seq | payload (BacktestTrade JSON) |
| `backtest_equity` | run_id, account, day | payload (EquityPoint JSON) |
| `holdout_uses` | strategy_id, strategy_version, parameter_hash | run_id, started_at_ms, start_ms, end_ms. Written before the calculation |
| `holdout_results` | strategy_id, strategy_version, parameter_hash | payload (HoldoutUse JSON) |

Migration `0008_memory.sql` (Phase 11). Triggers refuse any change or removal.
| Table | Primary key | Columns |
|---|---|---|
| `decision_records` | record_id | source, subject (unique together), kind, symbol, strategy_id, as_of_ms, payload |
| `decision_outcomes` | record_id, alternative (`ACCOUNT` = the account) | known_at_ms, payload |
| `supervisor_reviews` | proposal_id | payload (SupervisorReview JSON) |
| `change_proposals` | proposal_id | strategy_id, created_at_ms, payload |
| `experiments` | experiment_id | proposal_id, strategy_id, attempt (unique per strategy), started_at_ms, payload |
| `experiment_results` | experiment_id | payload |

Migration `0009_live_views.sql` (Phase 12).
| Table | Primary key | Columns |
|---|---|---|
| `latest_views` | component, symbol | at_ms, payload. The only table that is overwritten: display and health only |
| `market_samples` | symbol, at_ms | payload (MarketSample JSON) |
| `coin_scans` | symbol, as_of_ms | payload (CoinScan JSON) |
| `health_changes` | seq | at_ms, name, state, detail. No change or removal |
| `period_reports` | report_id (content hash) | kind, period_start_ms, generated_at_ms, final (once per period), payload. No change or removal |

Migration `0010_candidates.sql` (Phase 13): `candidate_outcomes`, one row per judged candidate. No change or removal.

Migration `0011_watch.sql`: strategies followed without trades. **Hypothetical**, apart from every paper table.

| Table | Key | Content |
|---|---|---|
| `watches` | watch_id (hash of strategy, version, rules, coins and start) | strategy_id, started_ms, payload (Watch JSON). No change or removal |
| `watch_periods` | watch_id, start_ms | end_ms, payload: judged closes, errors, missing candles, hash of the code. Each starts where the last ended. No change or removal |
| `watch_signals` | watch_id, as_of_ms, symbol | signal, btc (JSON). No change or removal |
| `watch_results` | watch_id | until_ms, payload (WatchResult JSON): calculated again every hour and replaced |

Migration `0012_trial.sql`: the AI trial (D-154). **An experiment with paper money**, apart from every paper table.

| Table | Key | Content |
|---|---|---|
| `trials` | trial_id (hash of rules, coins and start) | started_ms, payload (Trial JSON). No change or removal |
| `trial_playbooks` | playbook_id | trial_id, number, made_ms, payload: the strategies of the AI, what it saw, their tests on studied and unseen candles per year, without the halving cycle and without the estimated liquidations, what was tried and not used, `method` (1: one year of candles, 2: since 2020, 3: with estimated liquidations). No change or removal |
| `trial_decisions` | decision_id; one per trial and moment | as_of_ms, enters_ms, outcome, payload: signals offered, view, trades, verdict of the second reader, problems. No change or removal |
| `trial_entries` | decision_id, symbol | payload: the trade after the shared checks, at the first close after the answer. No change or removal |
| `trial_results` | trial_id, side (`AI`, `RULES`, `PRACTICE`) | until_ms, payload (WatchResult JSON): calculated again and replaced |

The questions of the trial are in `ai_calls`, with decision ids that start with `trial-`.

Migration `0014_practice.sql` (D-180): `practice_decisions` and `practice_entries`, with the columns of `trial_decisions` and `trial_entries`, for the practice account.
Its account starts at the first decision there. Questions: ids that start with `trial-practice-`. No change or removal.

Migration `0013_liquidations.sql` (D-167): kept from the first start of this version on. There is no history before it.

| Table | Key | Content |
|---|---|---|
| `liquidations` | — | symbol, at_ms, side of the **position** (`LONG`, `SHORT`), size, price (bankruptcy price). No change or removal |
| `liquidations_heard` | symbol, start_ms | end_ms: the stream was heard from start to end. Outside these times nothing is known |

The newest state for the dashboard is in `latest_views`: `liquidations`, and `liquidations check` (the comparison of the estimate with the real ones).

| Estimate (D-168, not a fact) | Definition |
|---|---|
| New positions | Rise of open interest in an hour, entered at (high + low + close) / 3 of that hour, as many long as short, a quarter each at 5, 10, 25 and 50 times |
| Level | Long: entry × (1 − 1/leverage + 0.5%). Short: entry × (1 + 1/leverage − 0.5%) |
| Gone | When a later 1H candle touches it, or after 14 days. When open interest falls, all shrink by the same part |
| Share | % of all open positions on that side |
| Cluster | Levels in the same step of 0.5% of price. The largest at most 10% from the close is named |
| Unknown | More than 2% of the hours of those 14 days missing, or no value for the newest hour |

Order books and public trades are not stored in the database. They, and liquidations, are recorded
on request to gzip files (below, D-045).

### Microstructure recording (`btcbot-microstructure`, version 1)
Gzip JSON lines. Line 1: `{"format", "version", "topics"}`. Then one row per message:
`{"rx": arrival time in UTC epoch microseconds, "m": raw Bybit message}`, or
`{"rx", "e": "reconnect"}` for a new connection. A file cut off by a crash can be read up to the cut.
