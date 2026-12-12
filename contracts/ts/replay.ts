import type { ReplayStep, ReviewQueueItem, ReviewSummary, TraceFinding } from "./artifacts";

/** Read-only projection for GET /runs/{run_id}/replay-view. Raw artifacts remain available. */
export interface ReplayView {
  schema_version: "v1";
  replay_view_version: "replay_view_v1";
  run_id: string;
  steps: (ReplayStep & { checkpoint?: string; request_step?: number; ts_ms?: number | null })[];
  snapshots: string[];
  flagged_steps: number[];
  trace: TraceFinding[];
  failures: TraceFinding[];
  queue: ReviewQueueItem[];
  labeled_items?: string[];
  summary: ReviewSummary;
  report: Record<string, unknown>;
}
