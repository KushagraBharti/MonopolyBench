import type { StateSnapshot } from './state'
import type { Event } from './events'

export type JobStatus = 'queued' | 'running' | 'paused' | 'recovering' | 'finalizing' | 'completed' | 'failed' | 'cancelled'
export interface ExecutionCost {
  version?: 'execution_cost_v1'
  known_total: number; openrouter_charge: number; provider_charge: number
  missing_calls: number; unknown_calls: number; calls: number
}
export interface CloudPlayer {
  player_id: string; name: string; openrouter_model_id: string
  reasoning: { effort: 'low' | 'medium' | 'high' }; provider: { only: string[] }
}
export interface CloudConfig {
  seed: number; run_id: string; players: CloudPlayer[]; max_turns: number | null; git_sha: string
  provider_mode?: 'demo' | 'test' | 'live'
  /** Pause threshold on recorded spend in USD. Calls already underway can exceed it. */
  cost_budget?: number | null
  response_policy?: { version: string; fallback_models: Record<string, string>; stages: string[]; trigger: string; max_resolver_calls: number }
}
export interface CloudJob {
  job_id: string; run_id: string; kind: 'single' | 'smoke' | 'campaign'; status: JobStatus
  campaign_id: string | null; cell_index?: number | null; config: CloudConfig; snapshot: StateSnapshot | null
  commit_seq: number; created_at: number; started_at: number | null; last_progress_at: number | null
  ended_at: number | null; outcome: { winner_player_id?: string; reason?: string } | null
  elapsed_seconds: number | null; progress_age_seconds: number | null
  rerun_of_job_id: string | null
  pause_reason: string | null; replay_status: string | null; export_status: string | null
  recovered: boolean; repaired: boolean; allowed_actions: string[]; cost: ExecutionCost
  slow: boolean
  snapshot_kind?: 'initial_preview' | 'committed'
}
interface LiveIdentity {
  schema_version: 'v2'; job_id: string; run_id: string
}
export interface CloudCommit extends LiveIdentity {
  type: 'SNAPSHOT' | 'EVENT'
  commit_seq: number; recovery_generation: number; last_event_seq?: number | null
  /** With snapshots=changes a null snapshot keeps the last board on this connection. */
  snapshot: StateSnapshot | null; events: Event[]; reset: boolean
}
export type CloudLive = (LiveIdentity & { type: 'HELLO' }) | CloudCommit
export interface CampaignReadiness { can_start: boolean; reasons: string[] }
/** Planned game for one board seed and one cyclic seat rotation. */
export interface CampaignPlannedCell {
  cell_index: number; run_id: string; seed: number; execution_rank: number; models_by_seat: string[]
}
export interface CampaignCell extends Partial<CampaignPlannedCell> {
  cell_index: number; seed: number; execution_rank: number
  job_id: string | null; job_status: JobStatus | null; rerun_count: number
  status?: string; not_started_reason?: string | null
  /** The game for this cell once it has been started, else null. */
  game?: CloudJob | null
  /** Unstarted cells allow 'start'; started cells mirror their job's controls. */
  allowed_actions?: string[]
}
export interface CampaignConfig {
  campaign_id?: string; study_label?: string; seeds?: number[]; concurrency?: number
  model_roster?: string; seat_permutation?: string; max_turns?: number | null
  budget_policy?: string; billing?: Record<string, string>
  /** Shared campaign spend limit in USD, across all games and reruns. */
  cost_budget?: number | null
  /** Cards and preparation summaries omit content. Full views include the frozen record. */
  research_freeze?: Record<string, { path: string; sha256: string; content?: unknown }>
  [key: string]: unknown
}
export interface CloudCampaign {
  campaign_id: string; display_name?: string; status: string; config?: CampaignConfig
  config_sha256?: string; git_sha?: string; image_digest?: string; created_at?: number
  readiness?: CampaignReadiness
  cells: CampaignCell[]
  /** Campaign snapshot packages prepared so far, scope 'campaign'. */
  exports?: CloudExport[]
}
/**
 * GET /api/exports row. `path` is a server path and must not be displayed.
 * Campaign packages are snapshots: they hold the finished games available when prepared, plus the manifest.
 */
export interface CloudExport {
  export_id: string; scope: 'job' | 'campaign'; scope_id: string; revision: number
  kind: 'completed' | 'diagnostic' | 'campaign'; bytes: number; created_at: number
  job_kind: string | null; run_id: string | null; campaign_id: string | null; cell_index?: number | null
  manifest_sha256: string; path?: string
  display_name?: string; download_url?: string; run_kind?: 'single' | 'smoke' | 'campaign' | null; source_url?: string
}
export interface CloudPreflightState { passed: boolean; created_at?: number }
/** GET /api/status */
export interface CloudStatus {
  demo: boolean; account_stop: unknown; drain?: boolean; free_disk: number; active_workers: number
  cost: ExecutionCost; preflight: CloudPreflightState | null
}
/** GET /api/jobs?view=cards. Older servers return the same page without workspace. */
export interface JobCards {
  jobs: (CloudJob & { snapshot_kind: 'initial_preview' | 'committed' })[]
  next_cursor: number | null
  workspace?: { demo: boolean; account_stop: boolean }
}
/** GET /api/campaigns/{id}?view=cards keeps the research references and omits their embedded files. */
export type CampaignDetailCards = CloudCampaign
/** GET /api/dashboard. Totals and activity are counted over all rows; recent lists are short samples. */
export interface CloudDashboard {
  totals: { games: number; campaigns: number; tests: number; exports: number }
  activity: { running: number; queued: number; paused: number; finalizing: number; recovering: number }
  recent_jobs: CloudJob[]
  recent_campaigns: CloudCampaign[]
  recent_exports: CloudExport[]
  status: { active_workers: number; account_stop: unknown; drain: boolean; free_disk: number; preflight: CloudPreflightState | null }
}
/** List views carry tile state only. Controls and boards come from detail responses. */
export type CampaignTile = Pick<CampaignCell, 'cell_index' | 'execution_rank' | 'job_id' | 'job_status' | 'status' | 'not_started_reason'>
export interface CampaignCard extends Pick<CloudCampaign, 'campaign_id' | 'status' | 'readiness'> {
  display_name: string
  cells: CampaignTile[]
}
export interface CampaignCards {
  campaigns: CampaignCard[]
  preflight: CloudPreflightState | null
}
export interface DashboardCards extends Omit<CloudDashboard, 'recent_jobs' | 'recent_campaigns'> {
  status: CloudDashboard['status'] & { demo: boolean }
  recent_campaigns: CampaignCard[]
  recent_jobs: (Pick<CloudJob, 'job_id' | 'kind' | 'status' | 'created_at' | 'cell_index' | 'export_status'> & {
    campaign_name: string | null; turn_index: number | null; models: string[]
  })[]
}
/** POST /api/campaigns/prepare: persisted seed draw, no games or provider calls. */
export interface CampaignPrepareRequest { name: string; seed_blocks: number; concurrency: number; cost_budget?: number | null }
export interface CampaignPreparation {
  preparation_id: string; config: CampaignConfig; cells: CampaignPlannedCell[]
  readiness: CampaignReadiness; git_sha: string; image_digest: string
}
/** POST /api/campaigns/create: freezes a preparation; never starts games. */
export interface CampaignCreateRequest { preparation_id: string; idempotency_key: string }
/** POST /api/games/prepare (count 1) and /api/smoke/prepare (count 1..20, max_turns 5..10). No games start. */
export interface GamePrepareRequest {
  models: string[]; effort: 'low' | 'medium' | 'high'; max_turns: number | null; cost_budget: number | null; count?: number
}
export interface GamePreparation { preparation_id: string; configs: CloudConfig[]; created_at: number; [key: string]: unknown }
export type GameReview = Pick<GamePreparation, 'preparation_id' | 'configs' | 'created_at'> & { demo: boolean }
export type GameLinks = Pick<CloudJob, 'job_id'>[]
/** POST /api/games and /api/smoke: starts the prepared games. */
export interface GameStartRequest { preparation_id: string; idempotency_key: string }
/** POST /api/resume-all preserves manual holds and reports games that could not resume. */
export interface ResumeAllResult {
  ok: true
  waiting_for_worker: string[]
  skipped: { job_id: string; reasons: string[] }[]
}
