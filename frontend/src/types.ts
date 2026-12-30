// The parts of the answers that the screens use. tests/test_dashboard_api.py checks them
// against the backend. Money and prices are text, so that no digit is lost on the way.

type Num = number | null;
type Dec = string | null;
type Listed<T> = T[] | Record<string, T>;

export interface Coin {
  symbol: string; current: boolean; at?: string; last_price?: string; change_24h_pct?: Num;
  turnover_24h?: Dec; funding_rate?: Dec; next_funding_time?: string | null; open_interest?: Dec;
  spread_bps?: Num; microstructure?: string | null;
}
export interface Market {
  market_status: string;
  btc: Coin & { regime: string | null; volatility_pct: Num; judged_at: string | null };
  btc_influence: { average_long_score: Num; coins: number; meaning: string };
  breadth: { rising: number; falling: number; measured: number };
  btc_prices: { at: string; price: Dec }[];
  coins: Coin[];
}

export interface ScanRow {
  symbol: string; at: string; current: boolean; decision: string; signal: string | null; strategies: string[];
  setup_quality: Num; price: Num; regime: string | null; btc_influence: Num; btc_stance: string | null;
  microstructure: string | null; event_restriction: string | null; event_score: Num; reasons: string[];
  entry: Dec; stop_loss: Dec; take_profits: string[]; stop_distance_pct: Num; cost_r: Num; net_reward_r: Num;
}
export interface Judged { at: string; symbol: string; strategies: string[]; stage: string; reasons: string[] }
export interface Scanner {
  ranking: string; signals: number; rows: ScanRow[]; candidates: Judged[];
  counts: { LONG: number; SHORT: number; NO_TRADE: number };
}

export interface Assessment {
  agent_role: string; direction: string; score: number; confidence: number; evidence: string[];
  rejected_evidence: string[]; contradictions: string[]; missing_data: string[]; invalidation: string | null;
  recommendation: string; veto: boolean; veto_reason: string | null;
}
export interface Decision {
  decision_id: string; symbol: string | null; as_of: string; outcome: string; research: boolean;
  debate: { from_role: string; to_role: string | null; argument: string; evidence: string[]; rejected_evidence: string[] }[];
  missing_agents: string[]; disagreements: string[]; blockers: string[]; reject_below: number; high_quality_at: number;
  final_score: Num; strategy_id: string | null; final_action: string; risk_veto: boolean; rationale: string;
  initial: Assessment[]; revised: Assessment[];
}
export interface Committee {
  score_meaning?: string; latest: Decision | null;
  decisions: {
    decision_id: string; symbol: string | null; as_of: string; outcome: string; final_action: string;
    final_score: Num; risk_veto: boolean; disagreements: number; research: boolean;
  }[];
}

export interface Results {
  trades: number; winning_trades: number; losing_trades: number; net_pnl: string; win_rate: Num; expectancy: Dec;
  profit_factor: Num; average_r: Num; sufficient: boolean; note: string;
}
export interface Strategy {
  strategy_id: string; version: string; title: string; status: string | null; may_give_candidates: boolean;
  permitted_regimes: { long?: string[]; short?: string[]; blocked?: string[] };
  paper: Results;
  study: null | {
    trades: number; net_pnl: string; win_rate: Num; profit_factor: Num; expectancy_r: Num; expectancy_low: Num;
    expectancy_high: Num; max_drawdown_pct: Num;
    regimes: Record<string, { trades: number; average_r: Num; low: Num; high: Num }>;
    verdicts: { stage: string; outcome: string; reason: string }[];
  };
}
export interface Played {
  trades: number; enough: boolean; net_pnl: string; win_rate: Num; profit_factor: Num; expectancy_r: Num;
  expectancy_low: Num; expectancy_high: Num; max_drawdown_pct: Num; average_without_best_5: Num; missing_funding: number;
  refusals: Record<string, number>;
}
export interface PlayedTrade {
  position_id: string; strategy_id: string; symbol: string; direction: string; opened_at: string; closed_at: string;
  entry_price: string; exits: string[]; net_pnl: string; net_r: string; data_gaps: number;
}
export interface PlayedOpen {
  position_id: string; strategy_id: string; symbol: string; direction: string; opened_at: string; entry_price: string;
  current_stop_loss: string;
}
export interface Watched {
  strategy_id: string; version: string; title: string; started_at: string; until: string | null; coins: number; needed_trades: number;
  missing_bars: number; errors: number; result: null | Played; trades: PlayedTrade[]; open: PlayedOpen[];
}
export interface Watching { note: string; watched: Watched[] }

export interface RuleTest {
  signals: number; trades: number; win_rate: Num; average_r: Num; without_best_5: Num; profit_factor: Num; net_pnl: number;
  max_drawdown_pct: number; years: { year: number; trades: number; average_r: Num }[];
}
export interface WrittenRule {
  rule: {
    name: string; trend: string; direction: string; chart: string; stop_atr: number; idea: string;
    conditions: { left: string; op: string; right: string }[];
  };
  design: RuleTest; unseen: RuleTest | null; without_cycle: RuleTest | null;
  without_clusters: RuleTest | null; kept: boolean; why: string;
}
export interface TrialAccount {
  side: string; since: string; start: string; balance: Dec; until: string | null; result: null | Played; trades: PlayedTrade[]; open: PlayedOpen[];
}
export interface TrialPick {
  symbol: string; direction: string; rule: string | null; confidence: number; reason: string; wrong_if: string;
  rejected: string | null; check: string;
}
export interface TrialChoice {
  decision_id: string; as_of: string; answered_at: string; because: string; coins: string[]; outcome: string; view: string;
  problems: string[]; signals: string[]; picks: TrialPick[];
}
export interface AiTrial {
  enabled: boolean; note: string; needed_trades: number; doing: string | null; problem: string | null;
  trial: null | { trial_id: string; started_at: string; symbols: string[] };
  playbook: null | {
    playbook_id: string; number: number; made_at: string; model: string; design_from: string; design_until: string;
    unseen_until: string; rounds: number; chosen_round: number; summary: string;
    observations: Record<string, Record<string, string[]>>; rules: WrittenRule[]; design_together: RuleTest; unseen_together: RuleTest;
    method: number; asked_for: string[]; all_written: string; without: string[]; tried_in_total: number;
  };
  plan: null | {
    as_of: string; next_look: string; playbook_id: string; full: string; closed_coins: Record<string, string>; rows: PlanRow[];
  };
  accounts: TrialAccount[]; counts: Record<string, number>; decisions: TrialChoice[];
  practice: { enabled: boolean; counts: Record<string, number>; decisions: TrialChoice[] };
  liquidations: null | { as_of: string; reach_pct: number; coins: Record<string, CoinLiquidations> };
  liquidations_check: null | { hours: number; needed_hours: number; agreement: Num; verdict: string };
}
export interface PlanRow {
  strategy: string; symbol: string; direction: string; chart: string; closes_at: string; price: Num;
  trend: string | null; wanted_trend: string; true: number; of: number;
  conditions: {
    text: string; holds: boolean | null; left: Num; right: Num; is_price: boolean; away_pct: Num; too_late: boolean;
  }[];
}
export interface HeardLiquidations { longs_usdt: number; shorts_usdt: number; heard_pct?: number; most_near_price?: number }
export interface CoinLiquidations {
  close: Num; real: null | Record<string, HeardLiquidations>;
  estimated: null | { shorts_above: number[][]; longs_below: number[][]; within_3_pct: { shorts_above: number; longs_below: number } };
}
export interface Strategies {
  note: string; strategies: Strategy[];
  study: null | { run_id: string; period_start: string; period_end: string; symbols: string[]; limitations: string[] };
}

export interface Position {
  position_id: string; symbol: string; direction: string; strategy_id: string; state: string; open_quantity: string;
  entry_price: string; initial_stop_loss: string; current_stop_loss: string; take_profits: string[]; leverage: string;
  margin: string; realised_pnl: string; fees_paid: string; funding_paid: string; opened_at: string;
  closed_at: string | null; net_pnl: string; net_r: Num; last_price?: string; unrealised_pnl?: string; remaining_risk?: string;
}
export interface Trading {
  kind: string | null; open: Position[]; closed: Position[]; closed_total: number; results?: Results;
  pending: {
    order_id: string; symbol: string; direction: string; order_type: string; quantity: string; limit_price: Dec;
    stop_loss: string; take_profits: string[]; risk: string; expires_at: string | null;
  }[];
}
export interface PositionDetail {
  position: Position;
  approval: null | {
    approved: boolean; risk_tier: string; risk_pct_applied: string; risk_amount: string; limited_by: string | null; waived: string[];
  };
  states: { at: string; to_state: string; reason: string }[];
  fills: { fill_id: string; at: string; purpose: string; quantity: string; price: string; fee: string }[];
  ledger: { at: string; kind: string; amount: string }[];
}
export interface Risk {
  limits: {
    risk_per_trade_pct: string; max_margin_per_trade_pct: string; max_leverage: string; max_new_trades_per_day: number;
    max_simultaneous_positions: number; max_daily_loss_pct: string;
    tiers: { normal_pct: string; elevated_pct: string; severe_pct: string; critical_pct: string };
  };
  account: null | {
    starting_balance: string; wallet_balance: string; equity: string; unrealised_pnl: string; daily_pnl: string;
    used_margin: string; available_margin: string; open_positions: number;
  };
  day?: {
    trading_day: string; loss_limit: string; loss_used: string; loss_left: string; trades: number; trades_left: number;
    locked: boolean; lock_reason: string | null;
  };
  portfolio?: {
    open_risk: string; long_notional: string; short_notional: string; net_notional: string; stress_up: Dec;
    stress_down: Dec; correlations: Record<string, number>;
  };
  equity_curve?: { day: string; equity: string }[];
  max_drawdown_pct?: Num;
  drawdown_note?: string;
}

export interface Zone { kind: string; low: number | string; high: number | string; favours: string; distance_pct: number }
export interface Frame {
  last_bar_closed_at: string; close: number; trend: string;
  regime: { primary?: string; secondary?: Listed<string>; unavailable?: Listed<string> } | null;
  indicators: Record<string, number>;
  swings_oldest_first: Listed<{ kind: string; label: string | null; price: number | string }>;
  valid_structure_events_oldest_first: Listed<{ type: string; direction: string; level: number | string }>;
  nearest_zones: Listed<Zone>;
}
export interface Structure { symbol: string; timeframes?: Record<string, Frame> }
export interface Liquidity {
  symbol: string;
  levels?: Record<string, { close: number; nearest: Listed<Zone> | null }>;
  book: null | {
    spread_bps: Num; bid_depth_usdt: Record<string, string> | null; ask_depth_usdt: Record<string, string> | null;
    walls: { side: string; price: string; notional_usdt: string; age_seconds: number; status: string }[];
    execution: { side: string; notional_usdt: string; total_cost_bps: Num; adequate: boolean; reasons: string[] }[];
  };
}
export interface OrderFlow {
  symbol: string;
  current?: {
    state: string; quality_score: Num; imbalance: Num; cvd: Dec; buy_sell_ratio: Num; book_synchronised: boolean;
    reject_recommended: boolean; reasons: string[];
  };
  history?: { at: string; imbalance: Num; spread_bps: Num; open_interest: Dec }[];
}
interface Stance {
  stance: string; score: Num; correlation: Num; correlation_sample_size: number; btc_shock_detected: boolean;
  features: Record<string, number>; reasons: Listed<string>; unavailable_inputs: Listed<string>;
}
export interface Btc {
  symbol: string; meaning: string; detail: Record<string, Stance> | null;
  coins: { symbol: string; at: string; current: boolean; stance: Record<string, string>; score: Record<string, Num> }[];
}

interface Story { title: string; source: string; url: string; category: string; verification: string }
export interface Events {
  note: string;
  assessments: {
    symbol: string; score: Num; restriction: string; entries_allowed: boolean; next_block_at: string | null; reasons: string[];
  }[];
  agenda: (Story & { start: string; end: string; macro_kind: string | null })[];
  news: (Story & { published_at: string; known_at: string })[];
  sources: { source_id: string; name: string; state: string; last_success_at: string | null; detail: string }[];
}

export interface Memory {
  note: string; decisions: Record<string, number>;
  process_and_result: Record<string, { profit: number; loss: number }>;
  refused_trades: Record<string, { refused: number; would_have_won: number; sum_r: string }>;
  alternatives: Record<string, { alternative: string; trades: number; difference_r: Num; low: Num; high: Num; verdict: string }[]>;
  calibration: { status: string; trades: number; reasons: string[] };
  experiments: {
    experiment_id: string; strategy_id: string; candidate_version: string; started_at: string;
    conclusion: string | null; trades: Num; average_r: Num;
  }[];
  proposals: { proposal_id: string; created_at: string; strategy_id: string; base_version: string; hypothesis: string; evidence: string[] }[];
}
export interface Supervisor {
  reviews: {
    review_id: string; symbol: string; direction: string; completed_at: string; verdict: string;
    findings: { area: string; verdict: string; reason: string }[];
  }[];
}

export interface Reports { reports: { report_id: string; kind: string; label: string; final: boolean; generated_at: string }[] }
export interface System {
  state: string; entries_allowed: boolean; blocking: string[]; note: string; database_mb: number;
  checks: { name: string; state: string; detail: string; required: boolean }[];
  heartbeats: { component: string; at: string; started_at: string; details: Record<string, string | number | boolean | null> }[];
  changes: { at: string; name: string; state: string; detail: string }[];
  problems: { kind: string; severity: string; detected_at: string; details: string; symbol: string | null; timeframe: string | null; stream: string | null }[];
}
