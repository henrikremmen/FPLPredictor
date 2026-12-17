/**
 * Response shapes for the FastAPI bridge (src/api.py), shared by the web app
 * and the mobile app.
 *
 * Endpoints return plain `-> dict`, not Pydantic `response_model`s, so these
 * are not generated from the OpenAPI schema (see openapi.d.ts). They are
 * verified against real payloads from the running backend; update them here
 * when a backend response shape changes.
 */

export type RiskProfile = "balanced" | "stable" | "upside";
export type Position = "GK" | "DEF" | "MID" | "FWD";

export interface Player {
  id: number;
  name: string;
  position: Position;
  team: string;
  team_id: number;
  opponent: string;
  price: number;
  selling_price?: number;
  recommended_points: number;
  decision_points?: number;
  point_range_q10_q90?: string;
  expected_60plus_appearances?: number;
  market_clean_sheet_probability?: number;
  market_team_expected_goals?: number;
  market_player_goal_probability?: number;
  market_player_assist_probability?: number;
  selected_by_percent?: number;
  transfers_in_event?: number;
  transfers_out_event?: number;
  price_change_percent?: number;
  price_change_projected_percent?: number;
  price_change_likelihood?: number;
  defensive_contribution_per_90?: number;
  status: string;
  news?: string;
  availability?: number;
  role?: "" | "C" | "VC";
  bench_order?: string;
}

export interface Lineup {
  formation: string;
  projected_total: number;
  expected_total: number;
  captain_margin: number;
  starters: Player[];
  bench: Player[];
}

export interface ChipStatus {
  available: boolean;
  used_event: number | null;
  blocked_consecutive: boolean;
  half: number;
  expires_after_gw: number;
}

export interface TeamResponse {
  session_id: string;
  entry_id: number;
  event: number;
  target_event: number;
  manager_name: string;
  team_name: string;
  bank: number;
  free_transfers: number;
  deadline: string;
  horizon: number;
  risk_profile: RiskProfile;
  forecast_path: string;
  forecast_context?: ForecastContext;
  chip_status: Record<string, ChipStatus>;
  overall_points?: number | null;
  overall_rank?: number | null;
  team_value?: number | null;
  squad_source: "fpl_public" | "manual_override";
  manual_changes: Array<{ out_id: number; out: string; in_id: number; in: string }>;
  squad: Player[];
  lineup: Lineup;
}

export interface SquadChange {
  out_id: number;
  in_id: number;
}

export interface SquadUpdateResponse extends TeamResponse {
  squad_update?: {
    mode: "synchronize" | "apply_transfers";
    changes: Array<{ out_id: number; out: string; in_id: number; in: string }>;
    bank_before: number;
    bank_after: number;
    free_transfers_before: number;
    free_transfers_after: number;
    hit: number;
  };
}

export interface AnalyticsTimelineRow {
  event: number;
  points: number;
  total_points: number;
  global_average: number;
  vs_average: number;
  cumulative_vs_average: number;
  overall_rank: number | null;
  rank_change: number | null;
  transfers: number;
  transfer_cost: number;
  transfer_swing: number;
  bench_points: number;
  team_value: number;
  value_change: number | null;
  captain: string | null;
  captain_bonus: number;
  captain_opportunity_loss: number;
  chip: string | null;
  finished: boolean;
}

export interface AnalyticsSquadPlayer {
  id: number;
  name: string;
  team: string;
  position: Position | "?";
  pick_position: number;
  multiplier: number;
  is_captain: boolean;
  is_vice_captain: boolean;
  raw_points: number;
  effective_points: number;
  global_ownership: number;
  league_ownership: number;
  league_effective_ownership: number;
  league_swing: number;
  minutes: number;
}

export interface RelativeImpact {
  id: number;
  name: string;
  team: string;
  raw_points: number;
  your_multiplier: number;
  league_effective_ownership: number;
  league_swing: number;
  owned: boolean;
}

export interface AnalyticsDecisionPlayer {
  id: number;
  name: string;
  team: string;
  position: Position;
  price: number;
  projection: number;
  league_effective_ownership: number;
  league_ownership: number;
  top1pct_effective_ownership: number;
  global_ownership: number;
  owned: boolean;
  projected_multiplier: number;
  rank_exposure: number;
  differential_value: number;
  threat_value: number;
  captain_rank_edge?: number;
  status: string;
  opponent: string;
}

export type TopCohort = "top100" | "legacy" | "top1pct" | "youtubers";

export interface TopPlayer {
  id: number;
  name: string;
  team: string;
  position: string;
  price?: number;
  projection?: number;
}

export interface TopManagerRow {
  entry: number;
  name: string;
  team_name: string;
  rank?: number;
  legacy_score?: number;
  typical_rank?: number;
  seasons?: number;
  top10k_seasons?: number;
  best_rank?: number;
  total: number;
  event_points: number;
  overall_rank: number | null;
  captain: number | null;
  captain_name: string | null;
  chip: string | null;
  hits: number;
  bank: number;
  value: number;
  match: number;
  shared: number;
  transfers: Array<{ out: string; in: string }>;
  chips_used: string[];
  fpl_url: string;
}

export interface TopManagers {
  available: boolean;
  cohort: TopCohort;
  meta?: {
    event: number;
    season: string;
    collected_at: string;
    event_finished: boolean;
    stale: boolean;
    size: number;
    total_players: number;
    population: number;
    sample_pages: number;
    margin_pp: number | null;
  };
  catch_up?: {
    your_total: number | null;
    your_rank: number | null;
    threshold: number | null;
    cutoff_rank: number | null;
    gap: number | null;
    per_gameweek: number | null;
    remaining_gameweeks: number;
    average_total: number | null;
    trend: Array<{ event: number; threshold: number | null }>;
  };
  match?: { cohort: number };
  moves?: {
    basis: string | null;
    bought: Array<TopPlayer & { share: number }>;
    sold: Array<TopPlayer & { share: number }>;
    captains: Array<TopPlayer & { share: number }>;
    chips: Record<string, number>;
    average_hits: number;
  };
  template?: Array<TopPlayer & {
    effective_ownership: number; ownership: number; captain_rate: number; your_multiplier: number | null;
  }>;
  decisions?: { threats: AnalyticsDecisionPlayer[]; differentials: AnalyticsDecisionPlayer[]; leverage: AnalyticsDecisionPlayer[] };
  managers?: TopManagerRow[];
}

export interface CopyCheckMember {
  entry: number;
  name: string;
  team_name: string;
  is_you?: boolean;
  closest: { entry: number; name: string };
  signal: { label: "Strong" | "Some" | "Normal"; percentile: number; score: number };
  overlap: number;
  overlap_typical: number | null;
  overlap_percentile: number;
  same_buys: number;
  buys_percentile: number;
  follows: number;
  same_chips: Array<{ event: number; chip: string }>;
  evidence: Array<{ event: number; player: string; share: number }>;
  series: Array<{ event: number; overlap: number; typical: number | null }>;
  closest_friend: { entry: number; name: string; score: number; same_buys: number; follows: number } | null;
}

export interface CopyCheck {
  available: boolean;
  league?: { id: number; name: string };
  leagues?: Array<{ id: number; name: string }>;
  season?: string;
  event_through?: number;
  collected_at?: string;
  baseline_size?: number;
  creators?: Array<{ entry: number; name: string }>;
  members?: CopyCheckMember[];
  friends?: { members: Array<{ entry: number; name: string }>; scores: Array<Array<number | null>> };
}

export interface TopManagersStatus {
  state: "idle" | "running" | "complete" | "failed";
  error: string | null;
  phase: string;
  done: number;
  total: number;
}

export interface ManagerAnalytics {
  entry_id: number;
  manager_name: string;
  team_name: string;
  available_events: number[];
  completed_events: number[];
  selected_event: number;
  benchmark_event: number;
  leagues: Array<{ id: number; name: string; league_type: string }>;
  selected_league_id: number | null;
  summary: {
    total_points: number;
    overall_rank: number | null;
    percentile: number | null;
    average_points: number;
    points_vs_global_average: number;
    best_week: { event: number; points: number };
    worst_week: { event: number; points: number };
    bench_points: number;
    transfer_cost: number;
    transfer_swing: number;
    captain_bonus: number;
    captain_opportunity_loss: number;
    team_value: number;
  };
  global_benchmark: {
    sample_label: string;
    sample_size: number;
    sample_average_total: number | null;
    points_gap: number | null;
    ownership: Array<{
      id: number; name: string; effective_ownership: number; ownership: number;
      captain_rate: number; global_ownership: number;
    }>;
  } | null;
  timeline: AnalyticsTimelineRow[];
  position_points: Record<Position, number>;
  gameweek: {
    event: number;
    points: number;
    squad: AnalyticsSquadPlayer[];
    captain: AnalyticsSquadPlayer | null;
    best_contributors: AnalyticsSquadPlayer[];
    missed_bench_points: number;
    relative_gain: number;
    top_gains: RelativeImpact[];
    top_losses: RelativeImpact[];
  };
  league: null | {
    id: number;
    name: string;
    member_count: number;
    analyzed_managers: number;
    sampled: boolean;
    your_rank: number | null;
    gap_to_leader: number | null;
    leader: null | { team_name: string; manager_name: string; total_points: number };
    standings: Array<{
      rank: number | null; last_rank: number | null; entry: number;
      team_name: string; manager_name: string; event_points: number;
      total_points: number; is_you: boolean;
    }>;
    development: Array<{
      event: number; rank: number; members: number; own_total: number;
      leader_total: number; gap_to_leader: number; league_average: number;
    }>;
    ownership: Array<{
      id: number; name: string; ownership: number; start_rate: number;
      captain_rate: number; effective_ownership: number; global_ownership: number;
    }>;
    mode: "protect" | "balanced" | "chase";
    advice: string;
  };
  decisions: {
    horizon: number;
    forecast_events: number[];
    differentials: AnalyticsDecisionPlayer[];
    threats: AnalyticsDecisionPlayer[];
    leverage: AnalyticsDecisionPlayer[];
    captain_matrix: AnalyticsDecisionPlayer[];
  };
  method: string;
  caveats: string[];
}

export interface TransferPlan {
  out: string;
  in: string;
  cost: number;
  money_left: number;
  lineup_gain: number;
  expected_gain: number;
  hit: number;
  net_gain: number;
  expected_net_gain: number;
  projected_total: number;
  is_global_optimum: boolean;
}

export interface TransferResponse {
  number: number;
  outgoing_ids: number[];
  global_optimum: boolean;
  plans: TransferPlan[];
}

export interface PlanWeek {
  event: number;
  transfers_out: string[];
  transfers_in: string[];
  free_transfers_before: number;
  paid_transfers: number;
  hit: number;
  bank: number;
  captain: string;
  formation: string;
  starters: string[];
  projected_points: number;
  chip?: string | null;
  bench?: string[];
  bench_value?: number;
  autosub?: LineupValue | null;
}

/** GET /api/team/{session}/fixtures — U16 fixture ticker. */
export interface FixtureTicker {
  scope: "squad" | "market";
  events: number[];
  note: string;
  players: Array<{ id: number; name: string; position: Position; team: string; owned: boolean; total_xp: number;
    weeks: Array<{ event: number; fixtures: number; opponent: string; xp: number; p60: number | null }> }>;
}

/** GET /api/team/{session}/shadow-summary — L2: the model's shadow season against your actual points. */
export interface ShadowSummary { available: boolean; first_event?: number; through_event?: number; rounds?: number; you?: number; policies?: Record<string, number> }

/** POST /api/team/{session}/news-assumptions — M20: Claude's reading of pasted team news, to accept or ignore. */
export interface NewsProposal { player_id: number; name: string; team: string; chance: number; status: "out" | "doubt" | "available" | "rested";
  return_gw: number | null; quote: string; current_chance: number | null }

/** P5: "Your assumptions" — the user's chance of playing (0–1), sent with every optimiser call. */
export interface ScenarioOverride { player_id: number; chance: number }

/** POST /api/team/{session}/scenarios — P5. */
export interface ScenarioPlan { name: string; first_week_out: string[]; first_week_in: string[]; net_points: number; hits: number;
  final_bank: number; free_transfers_after: number; gain_vs_hold: number | null; global_optimum: boolean }
export interface ScenarioComparison {
  plans: ScenarioPlan[];
  robustness: { scenarios: number; seed: number; chosen_share: Record<string, number>; mean_points: Record<string, number>; note: string };
  assumptions: Record<string, number>;
}
export interface Breakpoint { player_id: number; name: string; current_chance: number; threshold: number | null; above?: string; below?: string; message: string }

/** U19: decision journal entry. */
export interface JournalEntry {
  event: number; recorded_at: string; deadline: string; forecast_at: string | null; counts: boolean; file: string;
  advice: { decision: string; title: string; reason: string; out: string[]; in: string[]; captain: string };
  alternatives: Array<{ name: string; first_week_out: string[]; first_week_in: string[]; net_points: number; gain_vs_hold: number | null }>;
  choice: { kind: "follow" | "roll" | "other"; label: string; note: string };
  outcome?: { advised_xi_points: number | null; hold_xi_points: number | null; note: string };
}

/** P3: XI forecast versus the expectation with autosubs and vice-captain. */
export interface LineupValue { xi_expected: number; expected_with_autosubs: number; bench_and_vice_value: number; draws: number; note: string }

/** POST /api/team/{session}/this-week — W1: the week's steps, from the same cached results as the other pages. */
export interface ThisWeek {
  strategy: StrategyAdvice;
  /** XI, C/VC and bench order after the plan's first-week transfers. */
  lineup: Lineup;
  lineup_value: LineupValue;
  chips: ChipStrategy;
  robustness: ScenarioComparison["robustness"] | null;
  sell: Array<{ id: number; name: string; price: number }>;
  buy: Array<{ id: number; name: string; price: number }>;
}

/** P4: a hard plan requirement. */
export interface PlanRequirement { kind: "own_by" | "sell_in" | "max_club" | "max_position"; player_id?: number; event?: number; team_id?: number; position?: string; limit?: number }

export interface MultiweekPlan {
  weeks: PlanWeek[];
  total_projected_points: number;
  discounted_objective_points: number;
  discount: number;
  global_optimum: boolean;
  solver_message: string;
  mip_gap: number | null;
  caveat: string;
  bench_weights?: number[];
  bench_note?: string;
  chips_considered?: string[];
  chip_calendar?: Array<{ chip: string; event: number; alternative_event: number | null; gain_over_alternative: number }>;
  requirement_costs?: Array<PlanRequirement & { cost: number; weeks: number }>;
}

export type ChipDecision = "PLAY" | "CONSIDER" | "HOLD" | "UNAVAILABLE";

export interface ChipCandidate {
  chip: string;
  label: string;
  event: number;
  gain: number;
  projected_points: number;
  threshold: number;
  comparison_basis?: string;
  evaluation_events?: number[];
  decision: ChipDecision;
  available: boolean;
  reason: string;
  transfers_needed: number;
  squad: string[];
  double_players: number;
  blank_players: number;
}

export interface ChipStrategy {
  recommendation: string;
  summary: string;
  target_event: number;
  forecast_events: number[];
  horizon_limited: boolean;
  chip_status: Record<string, ChipStatus>;
  best_by_chip: ChipCandidate[];
  candidates: ChipCandidate[];
}

export interface SquadSelection {
  event: number;
  formation: string;
  projected_points: number;
  captain: string;
  vice_captain: string;
  starters: Player[];
  bench: Player[];
  squad: Player[];
  effective_cost: number;
  money_left: number;
  transfers_needed: number;
}

export interface WildcardSelection extends SquadSelection {
  horizon_events: number[];
  horizon_points_before_future_transfers: number;
  discount: number;
  roadmap: MultiweekPlan;
}

export interface RecommendedSquads {
  forecast_events: number[];
  free_hit_by_event: SquadSelection[];
  wildcard: WildcardSelection;
  method: string;
  caveat: string;
}

export interface StrategyPlayer {
  id: number;
  name: string;
  position: Position;
  team: string;
  opponent: string;
  price: number;
  points: number;
  decision_points: number;
  ownership: number | null;
  availability: number;
  status: string;
  news: string;
  price_change_percent: number | null;
  price_change_projected_percent: number | null;
  price_change_likelihood: number;
  value_score: number;
}

export interface StrategyAction {
  priority: number;
  severity: "urgent" | "decision" | "monitor" | "check";
  category: string;
  title: string;
  detail: string;
  view: string;
}

export interface StrategyAdvice {
  target_event: number;
  generated_at: string;
  headline: string;
  deadline: { deadline: string; hours_remaining: number | null; urgency: string };
  manager_context: {
    overall_points: number | null;
    overall_rank: number | null;
    team_value: number | null;
    risk_profile: RiskProfile;
  };
  transfer: {
    decision: "ROLL" | "HOLD" | "TRANSFER" | "HIT";
    title: string;
    reason: string;
    transfers_out: string[];
    transfers_in: string[];
    hit: number;
    free_transfers_before: number;
    bank_after: number | null;
    global_optimum: boolean;
    horizon: number;
    roll_comparison?: {
      evaluated: boolean; preferred_roll: boolean; gain_over_roll: number | null;
      minimum_gain: number; next_gw_lineup_gain: number | null;
      gain_lower_bound?: number | null;
      next_ft_if_move?: number | null; next_ft_if_roll?: number | null;
      incoming_starts_now: string[]; incoming_bench_now: string[];
      displaced_starters: string[]; candidate_out: string[]; candidate_in: string[];
    };
    hit_guard: {
      evaluated: boolean;
      avoided: boolean;
      model_gain_after_hit: number | null;
      required_uncertainty_buffer: number | null;
    };
    confidence: "high" | "medium" | "low";
    warnings: string[];
  };
  captain: {
    captain: StrategyPlayer;
    vice_captain: StrategyPlayer;
    alternatives: StrategyPlayer[];
    margin: number;
    confidence: "strong" | "medium" | "close";
    reason: string;
  };
  squad_health: {
    playable_players: number;
    flagged_players: StrategyPlayer[];
    flagged_starters: StrategyPlayer[];
    bench_expected_points: number;
    playable_outfield_bench: number;
    triple_ups: string[];
    rating: "healthy" | "watch" | "fragile";
  };
  price_alerts: {
    available: boolean;
    owned_at_risk: StrategyPlayer[];
    targets_rising: StrategyPlayer[];
    caveat: string;
  };
  watchlists: {
    top_targets: StrategyPlayer[];
    differentials: StrategyPlayer[];
    value: StrategyPlayer[];
    caveat: string;
  };
  schedule: Array<{ event: number; blank_players: number; double_players: number }>;
  actions: StrategyAction[];
  plan: MultiweekPlan;
  principles: string[];
  method: string;
  caveat: string;
}

export interface ForecastContext {
  revision: string;
  forecast_at: string | null;
  observed_at: string | null;
  player_data_at?: string | null;
  model_family: string | null;
  source_url: string;
}
export interface PlayerConstraints { locked_ids: number[]; excluded_ids: number[]; bench_weights?: number[]; overrides?: ScenarioOverride[];
  /** L3 autopilot policy for the strategy; omitted = 2.0 per transfer and any hit. */
  roll_margin?: number; max_hit?: number | null }
export interface PlayerDetail {
  injury_scenarios?: Array<{ GW: number; fixture: number; kickoff_time: string;
    reported_return: string; conservative_points: number; reported_return_points: number }>;
  player: Player & { news?: string; availability?: number; prediction?: number };
  weeks: Array<Player & { forecast_event: number }>;
  fixtures: Array<{ GW: number; fixture?: number; kickoff_time?: string; p_zero_minutes?: number;
    p_1_59_minutes?: number; p_60plus_minutes?: number; prediction_q10?: number; prediction_q90?: number }>;
  context: ForecastContext;
  news_added: string | null;
  minutes_note: string;
  uncertainty_note: string;
}
export interface SnapshotChanges {
  previous_at: string | null;
  current_at: string | null;
  message: string;
  changes: Array<{ id: number; name: string; fields: Record<string, { before: string | number | null; after: string | number | null }> }>;
}
export interface PlayerComparison {
  out_id: number; in_id: number; out: string; in: string;
  hold_points: number; buy_points: number; hit: number; net_gain: number; bank_after: number;
  weeks: Array<{ event: number; hold: number; buy: number; gain: number }>;
  players?: { outgoing: Player; incoming: Player };
  context: ForecastContext; caveat: string;
}
export interface RefreshStatus {
  state: string; stage: string; elapsed_seconds: number; captured: number; total: number | null; error: string | null;
}

/** GET /api/loop/status — lock window for the prospective loop (plan O2) and fpl-data freshness. */
export interface LoopStatus {
  event: number | null;
  deadline: string | null;
  hours_to_deadline: number | null;
  window_opens_at: string | null;
  window_open: boolean;
  locked: boolean;
  lock_bundle: string | null;
  /** O6: a loop-early-v1 bundle for the next round (counts in criterion v3 only). */
  early_bundle?: string | null;
  missed_locks: number[];
  /** Passed rounds with only an early bundle. */
  early_only?: number[];
  /** O7: the same line `update.sh` ends with. */
  status_line?: string;
  window_hours: number;
  command: string;
  job: { state: "idle" | "running" | "complete" | "failed"; error: string | null; result: Record<string, unknown> | null; elapsed_seconds: number };
  fpl_data: { checkout: boolean; latest_snapshot_at: string | null; age_hours: number | null; stale: boolean; exported_rounds: number[]; alert_hours: number };
}

/** GET /api/data-quality — plan O3. */
export interface DataQuality {
  generated_at: string;
  fpl_data: LoopStatus["fpl_data"] & { latest_snapshot_at: string | null };
  capture: { capture?: string; forecast_at?: string; age_hours?: number; odds_coverage?: Record<string, number>; market_fallback_share?: number | null; sources?: Record<string, { ok: boolean; received_at: string | null }> };
  code_coverage: { players: number; with_history: number; share: number | null };
  understat: string;
  missed_locks: number[];
  last_evaluated_round: number | null;
  consequences: string[];
}

/** GET /api/model-card — plan E4. */
export interface ModelCard {
  generated_at: string | null;
  production: { model_path: string | null; model_family: string | null; caveat: string | null };
  rounds: { shown: number; counted_v1: number; counted_v2: number; counted_v3?: number; needed: number };
  leaderboard: Array<{ model: string; rounds_shown: number; rounds_counted: number; team_points_diff_mean: number | null; team_points_diff_ci: [number, number] | null; weekly_MAE_mean: number | null; weekly_MAE_diff_mean: number | null; brier_60plus_mean: number | null; interval_coverage_mean: number | null; criterion_met: boolean }>;
  criterion_v2: Array<{ model: string; role: string; rounds: number; mae_diff_mean: number | null; mae_diff_ci: [number, number] | null; criterion_met: boolean }>;
  calibration: { brier_60plus: number | null; interval_coverage: number | null; interval_nominal: number; minutes_recalibration: { rounds: number; needed: number } | null };
  /** E8: each model against FPL's ep_next per round, from the newest replay (diagnostics, never counted). */
  skill_ladder?: SkillLadder | null;
  claim: string;
  limitations: string[];
  data_quality: DataQuality;
}

export interface SkillLadderRow { model: string; rounds: number; points_diff_mean: number | null; points_ci: [number, number] | null; mae_diff_mean: number | null; mae_diff_ci: [number, number] | null }
export interface SkillLadder {
  replay_folder: string;
  generated_at: string;
  reference: string;
  explored_season_caveat: string | null;
  sources: Partial<Record<"locked" | "replay", { rounds: string[]; rows: SkillLadderRow[] }>>;
}

export interface HealthResponse {
  status: string;
  uptime_seconds: number;
  active_sessions: number;
}

/** GET /api/team/{session}/timeline — every Gameweek of the public FPL team. */
export interface TimelinePlayer {
  id: number;
  name: string;
  team: string;
  position: Position | "?";
}

export interface TimelinePick extends TimelinePlayer {
  /** 1–11 starting XI, 12–15 bench order. */
  slot: number;
  multiplier: number;
  is_captain: boolean;
  is_vice_captain: boolean;
  points: number;
  minutes: number;
}

export interface TimelineTransfer {
  in: TimelinePlayer & { cost: number };
  out: TimelinePlayer & { cost: number };
}

export interface TimelineWeek {
  event: number;
  points: number;
  total_points: number;
  rank: number | null;
  overall_rank: number | null;
  /** Positive means the overall rank improved. */
  rank_change: number | null;
  bank: number;
  value: number;
  transfers_made: number;
  transfer_cost: number;
  bench_points: number;
  chip: string | null;
  picks: TimelinePick[];
  automatic_subs: { in: TimelinePlayer; out: TimelinePlayer }[];
  transfers: TimelineTransfer[];
  /** FPL has data-checked the round; points will not change. */
  final: boolean;
}

export interface TeamTimeline {
  entry_id: number;
  weeks: TimelineWeek[];
  caveat: string;
}
