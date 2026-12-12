import type { StateSnapshot } from "./state";
import type { Event } from "./events";
import type { MicroPromptCondition } from "./micro";
import type { PromptPipelineMarker } from "./research";

export type ArtifactKind = "json" | "jsonl";

/** Operator request at a verified boundary, recorded before the terminal event. */
export interface OperatorStop {
  schema_version: "v1";
  run_id: string;
  reason: string;
  action_count: number;
  event_count: number;
}

export interface ArtifactIndexEntry {
  name: string;
  path: string;
  exists: boolean;
  kind: ArtifactKind;
}

export interface ArtifactIndex {
  run_id: string;
  artifacts: ArtifactIndexEntry[];
}

export interface JsonArtifact<T = unknown> {
  kind: "json";
  content: T;
}

export interface JsonlArtifact<T = unknown> {
  kind: "jsonl";
  rows: T[];
}

export type RunArtifact<T = unknown> = (JsonArtifact<T> | JsonlArtifact<T>) & {
  run_id: string;
  artifact: string;
};

export type BatchArtifact<T = unknown> = (JsonArtifact<T> | JsonlArtifact<T>) & {
  batch_id: string;
  artifact: string;
};

export interface SnapshotIndexEntry {
  name: string;
  path: string;
}

export interface SnapshotIndex {
  run_id: string;
  snapshots: SnapshotIndexEntry[];
}

export interface ArtifactManifestEntry {
  label: string;
  path: string;
  /** Absent on historical micro batch inventories. */
  relative_path?: string;
  exists: boolean;
  bytes?: number;
  sha256?: string;
}

export interface ArtifactManifest {
  schema_version: "v1";
  manifest_version: "artifact_manifest_v1" | "batch_artifact_manifest_v1" |
    "micro_research_artifact_manifest_v1" | "long_horizon_campaign_artifact_manifest_v1";
  run_id?: string;
  batch_dir?: string;
  artifact_dir?: string;
  campaign_dir?: string;
  run_dir?: string;
  created_at?: string;
  artifacts: ArtifactManifestEntry[];
}

export interface ReplayReport {
  schema_version: "v1";
  replay_report_version: string;
  run_id?: string;
  status: string;
  original_event_count?: number;
  replay_event_count?: number;
  state_status?: string;
  artifact_status?: string;
  state_original_canonical_hash?: string | null;
  state_replay_canonical_hash?: string | null;
  artifact_original_canonical_hash?: string | null;
  artifact_replay_canonical_hash?: string | null;
  original_canonical_hash?: string | null;
  replay_canonical_hash?: string | null;
  // Older reports used different names for replay totals and hashes.
  replayed_event_count?: number;
  original_event_hash?: string | null;
  replayed_event_hash?: string | null;
  [key: string]: unknown;
}

export interface BatchReplayReport {
  schema_version: "v1";
  replay_report_version: "batch_replay_report_v2";
  run_count: number;
  status_counts: Record<string, number>;
  state_status_counts: Record<string, number>;
  artifact_status_counts: Record<string, number>;
  pass_rate: number;
  state_pass_rate: number;
  artifact_pass_rate: number;
}

export interface ReplayStep {
  schema_version?: "v1";
  replay_step_version?: "replay_step_v1";
  run_id?: string;
  step_index: number;
  event_seq?: number | null;
  event_id?: string | null;
  event?: Event;
  type?: string;
  seq?: number | null;
  turn_index?: number | null;
  event_type: string;
  decision_id?: string | null;
  is_major?: boolean;
  actor?: { kind?: string; player_id?: string | null } | null;
  payload?: Record<string, unknown>;
}

// Historical saved steps stored event data in a nested envelope.
export type LegacyReplayStep = Omit<ReplayStep, "event_type" | "event"> & {
  event_type?: string;
  event?: {
    type?: string;
    seq?: number | null;
    turn_index?: number | null;
    actor?: ReplayStep["actor"];
    payload?: Record<string, unknown>;
  };
};

export interface ReplayFlag {
  schema_version?: "v1";
  replay_flag_version?: "replay_flag_v1";
  flag_id?: string;
  run_id?: string;
  event_id?: string | null;
  step_index?: number;
  seq?: number;
  event_seq?: number | null;
  turn_index?: number | null;
  event_type?: string;
  flag_type?: string;
  category?: string;
  summary?: string;
  label?: string;
  severity?: string;
  decision_id?: string | null;
}

export interface TraceFinding {
  schema_version?: "v1";
  finding_id?: string;
  finding_type?: string;
  kind?: string;
  severity?: string;
  status?: string;
  run_id?: string;
  decision_id?: string | null;
  event_id?: string | null;
  event_seq?: number | null;
  event_seq_start?: number | null;
  event_seq_end?: number | null;
  turn_index?: number | null;
  player_id?: string | null;
  model_id?: string | null;
  human_review_required?: boolean;
  human_review_status?: string;
  evidence?: unknown;
  summary?: string | null;
}

export interface ReviewQueueItem {
  queue_item_id: string;
  origin?: string;
  event_seq?: number;
  run_id?: string;
  batch_id?: string | null;
  decision_id?: string | null;
  turn_index?: number | null;
  player_id?: string | null;
  model_id?: string | null;
  finding_ids?: string[];
  failure_ids?: string[];
  severity?: string;
  reason_for_review?: string;
  suggested_labels?: string[];
  artifact_paths?: Record<string, string>;
  status?: string;
}

export interface ReviewLabel {
  schema_version?: "v1";
  label_version?: "review_label_v1";
  label_id: string;
  run_id: string;
  queue_item_id?: string | null;
  reviewer_id: string;
  reviewed_at: string;
  selected_labels: string[];
  confidence?: number | null;
  notes?: string;
  adjudication_status?: string;
  gold_label?: boolean;
  evidence_references?: unknown[];
}

export interface ReviewSummary {
  schema_version?: "v1";
  review_summary_version: "review_summary_v1";
  run_id: string;
  label_count: number;
  gold_label_count?: number;
  by_label: Record<string, number>;
  by_reviewer: Record<string, number>;
}

export interface ScorecardDecision {
  attempt_count: number;
  /** Present in scorecard_v4. Null if no model attempt was made. */
  valid_first_response?: boolean | null;
  [key: string]: unknown;
}

export interface ScorecardArtifact {
  schema_version: "v1";
  scorecard_version: string;
  run_id?: string;
  run: Record<string, unknown> & {
    rank_definition?: string;
    terminal_holdings_reconciled?: true;
    total_property_purchase_count?: number;
    total_property_transfer_count?: number;
    reliability_metrics?: { invalid_attempt_rate: number | null; invalid_decision_rate: number | null };
  };
  players: (Record<string, unknown> & {
    player_id?: string;
    valid_first_response_count?: number;
    valid_first_response_rate?: number | null;
  })[];
  decision_rows?: ScorecardDecision[];
  event_rows?: Record<string, unknown>[];
  [key: string]: unknown;
}

export type CostCoverage = "complete" | "partial_or_missing";

export interface CostTotals {
  cost: number | null;
  known_cost_subtotal: number;
  missing_cost_attempt_count: number;
  [key: string]: unknown;
}

interface ReviewCostBase {
  schema_version: "v1";
  batch_id: string;
  batch_type: string;
  source: "openrouter_actuals_only";
  local_tokenizer_estimates_used: false;
  run_count: number;
  call_count: number;
  decision_count: number;
  [key: string]: unknown;
}

/** Older aggregates can report a numeric subtotal even with missing calls. */
export type ReviewCostAggregate = ReviewCostBase & (
  | { review_cost_aggregate_version: "review_cost_aggregate_v1"; totals: Record<string, unknown> }
  | {
      review_cost_aggregate_version: "review_cost_aggregate_v2";
      review_metrics_version?: "review_metrics_v2";
      missing_usage_ledger_count: number;
      missing_decision_ledger_count?: number;
      eligible_review_items?: number;
      omitted_review_items?: number;
      totals: CostTotals;
      by_model: Record<string, CostTotals>;
      by_participant?: Record<string, CostTotals>;
      by_run: Record<string, CostTotals>;
      by_player: Record<string, CostTotals>;
      by_decision_type: Record<string, CostTotals>;
      by_turn: CostTotals[];
    }
);

export interface UsageReport {
  schema_version: "v1";
  usage_accounting_version: string;
  source: string;
  local_tokenizer_estimates_used: false;
  cost_coverage?: CostCoverage;
  token_coverage?: CostCoverage;
  known_cost_subtotal?: number;
  known_token_subtotal?: number;
  missing_cost_attempt_count?: number;
  missing_token_attempt_count?: number;
  total_actual_cost?: number | null;
  totals?: Record<string, unknown> & { cost?: number | null; total_tokens?: number | null };
  by_model?: Record<string, unknown>;
  by_player?: Record<string, unknown>;
  [key: string]: unknown;
}

type BudgetPolicy = "stop_immediately" | "report_only";

/** Saved batch_config.json. A mixed batch points to independently inspectable components. */
export type BatchConfig = {
  schema_version: "v1";
  batch_protocol_version: "batch_protocol_v1";
  batch_id: string;
  prompt_pipeline: PromptPipelineMarker;
  [key: string]: unknown;
} & (
  | { batch_type: "mixed"; components: { component_type: "full_game" | "micro_suite"; run_index_jsonl: string }[] }
  | ({
      matches: number;
      seat_permutation: "latin_square" | "full" | "seeded_random" | "configured_order";
      batch_seed: number;
      max_turns: number | null;
      run_artifact_root?: string;
      cost_budget: number;
      cost_budget_unit: string;
      budget_policy: BudgetPolicy;
      token_budget?: number | null;
      concurrency: number;
      resume: boolean;
      continue_on_failure: boolean;
    } & (
      | { batch_type: "full_game"; seeds: number[]; max_trade_exchanges?: number; max_auction_actions?: number }
      | { batch_type: "micro_suite"; seeds: []; micro_suite_id: string; scenario_ids: string[];
          model_ids: string[]; models: { openrouter_model_id: string; [key: string]: unknown }[];
          prompt_condition: MicroPromptCondition }
    ))
);

export type BudgetReport = {
  schema_version: "v1";
  budget_policy: BudgetPolicy;
  token_budget: number | null;
  stop_reason: string | null;
  cost_coverage?: CostCoverage;
  known_cost_subtotal?: number;
  token_coverage?: CostCoverage;
  known_token_subtotal?: number;
  [key: string]: unknown;
} & (
  | { budget_report_version: "budget_report_v1"; budget: number;
      total_actual_tokens: number | null; total_actual_cost: number | null }
  | { budget_report_version: "micro_batch_budget_report_v1"; cost_budget: number;
      actual_tokens: number | null; actual_cost: number | null }
);

export interface BatchListItem {
  batch_id: string;
  batch_dir: string;
  run_count?: number | null;
  manifest_exists: boolean;
}

export interface BatchList {
  batches: BatchListItem[];
}

export interface BatchDetail {
  schema_version?: "v1";
  batch_id: string;
  batch_dir: string;
  manifest: Record<string, unknown>;
  config: Record<string, unknown>;
  leaderboard: Record<string, unknown>;
}

export interface BatchArtifactIndex {
  batch_id: string;
  artifacts: ArtifactIndexEntry[];
  model_cards: {
    card_id: string;
    json_path: string;
    markdown_path: string;
  }[];
}

type SeedInterval = { lower: number; upper: number; margin: number } | null;

export interface ModelCard {
  schema_version: "v1";
  model_card_version: "model_card_v1";
  metrics_version?: "seed_blocks_v2";
  full_game_count?: number;
  seat_count?: number;
  seed_count?: number;
  missing_seed_game_count?: number;
  model_id: string;
  benchmark_version: string;
  scoring_version?: string | null;
  failure_taxonomy_version?: string;
  trace_analyzer_version?: string;
  prompt_pipeline: PromptPipelineMarker & Record<string, unknown>;
  decisions?: {
    total_decisions: number | null;
    valid_first_response_count: number | null;
    valid_first_response_rate: number | null;
    [key: string]: unknown;
  };
  usage: Record<string, unknown> & { games_with_cost?: number; cost_per_game?: number | null };
  performance: Record<string, unknown> & {
    outcome_unit?: "seat";
    cluster_unit?: "seed";
    win_rate_ci95?: SeedInterval;
    final_net_worth_ci95?: SeedInterval;
  };
  behavior: Record<string, unknown> & {
    failure_taxonomy_counts?: Record<string, number>;
    failure_sources?: {
      failure_taxonomy_version: string;
      trace_analyzer_version: string;
      run_count: number;
      by_finding_type: Record<string, number>;
    }[];
    missing_failure_run_ids?: string[];
  };
  failures?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface BatchModelCard {
  batch_id: string;
  card_id: string;
  json: Record<string, unknown>;
  markdown: string | null;
}

export interface RunListItem {
  run_id: string;
  run_dir: string;
  mode?: string | null;
  seed?: number | null;
  winner_player_id?: string | null;
  turn_count?: number | null;
  reason?: string | null;
  summary_exists?: boolean;
  scorecard_exists?: boolean;
  replay_report_exists?: boolean;
  replay_status?: string | null;
  state_replay_report_exists?: boolean;
  artifact_replay_report_exists?: boolean;
}

export interface RunList {
  runs: RunListItem[];
}

export interface RunDetail {
  schema_version?: "v1";
  run_id: string;
  run_dir: string;
  summary: Record<string, unknown>;
  run_config: Record<string, unknown>;
  players: Record<string, unknown>;
  seat_assignment: Record<string, unknown>;
  scorecard: Record<string, unknown>;
  usage: Record<string, unknown>;
  replay_report: Record<string, unknown>;
  state_replay_report: Record<string, unknown>;
  artifact_replay_report: Record<string, unknown>;
  trace_summary: Record<string, unknown>;
  failure_summary: Record<string, unknown>;
}

export interface ModelDetail {
  schema_version?: "v1";
  model_id: string;
  /** Unique games containing this model. */
  game_count: number;
  /** Occupied seats, including multiple seats in one game. */
  seat_count?: number;
  win_count: number;
  /** Wins divided by occupied seats. */
  win_rate?: number | null;
  average_final_net_worth?: number | null;
  total_cost: number | null;
  known_cost_subtotal?: number;
  total_tokens: number;
  runs: Record<string, unknown>[];
}

export type SnapshotContent = StateSnapshot;
