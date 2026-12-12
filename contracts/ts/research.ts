export type PromptPipelineMarker = {
  status: 'unchanged'
  note?: string
}

export type LongHorizonSeedEntry = {
  seed: number
  label: string
  rationale: string
}

/** Previously observed seeds outside the registered cohorts. Never a draw pool. */
export type SeedExclusions = {
  schema_version: 'v1'
  groups: Record<string, number[]>
}

export type LongHorizonSeedCohort = {
  cohort_id: string
  version: string
  description: string
  intended_use: string
  source_cohorts?: string[]
  seeds: LongHorizonSeedEntry[]
}

export type LongHorizonSeedRegistry = {
  schema_version: 'v1'
  registry_version: 'long_horizon_seed_registry_v1'
  benchmark_id: 'monopoly-long-v1'
  description: string
  cohorts: Record<string, LongHorizonSeedCohort>
  prompt_pipeline: PromptPipelineMarker
}

export type ResearchActorType = 'llm' | 'baseline'

export type ResearchBillingPolicy = {
  mode: 'byok_required' | 'openrouter_credits'
  expected_provider: string
}

export type ResearchActor = {
  actor_id: string
  actor_type: ResearchActorType
  baseline_id?: string
  display_name: string
  openrouter_model_id?: string
  reasoning?: { effort: 'low' | 'medium' | 'high' } | null
  provider?: {
    only?: string[]
    order?: string[]
    allow_fallbacks?: boolean
    require_parameters?: boolean
  }
  billing_policy?: ResearchBillingPolicy
  top_p?: number | null
  enabled: boolean
  cost_budget_group: string
  notes: string
}

export type LongHorizonModelRoster = {
  roster_id: string
  version: string
  description: string
  actor_ids: string[]
}

export type LongHorizonModelRosterRegistry = {
  schema_version: 'v1'
  registry_version: 'long_horizon_model_roster_registry_v1'
  benchmark_id: 'monopoly-long-v1'
  description: string
  actors: Record<string, ResearchActor>
  rosters: Record<string, LongHorizonModelRoster>
  prompt_pipeline: PromptPipelineMarker
}

export type CampaignResponsePolicy = {
  version: string
  fallback_models: Record<string, string>
  stages: string[]
  trigger: string
  max_resolver_calls: number
}

export type CampaignFreezeRecord = {
  path: string
  sha256: string
  content: Record<string, unknown>
}

export type LongHorizonCampaignConfigV2 = {
  schema_version: 'v2'
  campaign_config_version: 'long_horizon_campaign_config_v2'
  campaign_id: string
  benchmark_id: 'monopoly-long-v1'
  seed_cohort: string
  model_roster: string
  seeds: number[]
  repetitions_per_seed: 1
  seat_permutation: 'cyclic_4'
  max_turns: null
  max_trade_exchanges?: 20
  max_auction_actions?: 200
  concurrency?: number
  execution_order_seed: number
  execution_policy_version: 'execution_policy_v1' | 'execution_policy_v2' | 'execution_policy_v3'
  rerun_policy: { max_reruns_per_cell: 1; same_seed_and_seats: true }
  billing: { enforcement: 'observe'; [provider: string]: string }
  prompt_pipeline: PromptPipelineMarker
  preflight?: { version: string; max_age_hours: number }
  response_policy?: CampaignResponsePolicy
  paper_model_labels?: Record<string, string>
  study_label?: string
  research_freeze?: Record<string, CampaignFreezeRecord>
  budget_policy?: string
  /** Shared campaign spend limit in USD, across all games and reruns. */
  cost_budget?: number
  minimum_available_credits?: number
  execution_preflight_path?: string
  maximum_preflight_age_hours?: number
  require_preflight_authorization?: boolean
  dry_run?: boolean
  resume?: boolean
  continue_on_failure?: boolean
  replay_after_run?: boolean
  build_scorecard_after_run?: boolean
  build_trace_after_run?: boolean
  build_failure_taxonomy_after_run?: boolean
}

export type LongHorizonCampaignConfig = {
  schema_version: 'v1'
  campaign_config_version: 'long_horizon_campaign_config_v1'
  campaign_id: string
  benchmark_id: 'monopoly-long-v1'
  seed_cohort: string
  model_roster: string
  repetitions_per_seed: number
  seat_permutation: 'latin_square' | 'full' | 'seeded_random' | 'configured_order'
  max_turns: number | null
  max_trade_exchanges?: number
  max_auction_actions?: number
  cost_budget?: number
  minimum_available_credits?: number
  execution_preflight_path?: string
  maximum_preflight_age_hours?: number
  require_preflight_authorization?: boolean
  concurrency?: number
  execution_order_seed?: number
  budget_policy?: string
  dry_run: boolean
  resume?: boolean
  continue_on_failure?: boolean
  replay_after_run?: boolean
  build_scorecard_after_run?: boolean
  build_trace_after_run?: boolean
  build_failure_taxonomy_after_run?: boolean
  prompt_pipeline: PromptPipelineMarker
}
