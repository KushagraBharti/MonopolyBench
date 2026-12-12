import { getApiBaseUrl } from '@/net/ws';
import type { ReplayView } from '@contracts/replay';
import { readJson } from './http';
import type {
  BatchArtifact,
  BatchArtifactIndex,
  BatchDetail,
  BatchList,
  BatchModelCard,
  ModelDetail,
  LegacyReplayStep,
  ReplayFlag,
  TraceFinding,
  ReviewLabel,
  ReviewQueueItem,
  ReviewSummary,
  RunDetail,
  RunList,
  SnapshotIndex,
  StateSnapshot,
} from '@/net/contracts';

export type {
  ArtifactIndex,
  ArtifactIndexEntry,
  ArtifactManifest,
  BatchArtifact,
  BatchArtifactIndex,
  BatchDetail,
  BatchList,
  BatchListItem,
  BatchModelCard,
  JsonArtifact,
  JsonlArtifact,
  LegacyReplayStep,
  ModelDetail,
  ReplayFlag,
  ReplayReport,
  ReplayStep,
  ReviewLabel,
  ReviewQueueItem,
  ReviewSummary,
  RunDetail,
  RunArtifact,
  RunList,
  RunListItem,
  ScorecardArtifact,
  SnapshotIndex,
  SnapshotIndexEntry,
  TraceFinding,
  UsageReport,
} from '@/net/contracts';

const apiGet = async <T>(path: string, signal?: AbortSignal): Promise<T> =>
  readJson<T>(await fetch(`${getApiBaseUrl()}${path}`, { signal }));

const apiPost = async <T>(path: string, body: unknown): Promise<T> => {
  const res = await fetch(`${getApiBaseUrl()}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  return readJson<T>(res);
};

export const fetchRuns = (): Promise<RunList> => apiGet('/runs');

export const fetchRun = (runId: string): Promise<RunDetail> =>
  apiGet(`/runs/${encodeURIComponent(runId)}`);

export const fetchModel = (modelId: string): Promise<ModelDetail> =>
  apiGet(`/models/${encodeURIComponent(modelId)}`);

const runPath = (id: string) => `/runs/${encodeURIComponent(id)}`;

// Older servers have only the individual artifact endpoints. Only absence is
// optional. Surface denied, corrupt and interrupted reads to the reviewer.
async function optional<T>(path: string, signal: AbortSignal) {
  const res = await fetch(getApiBaseUrl() + path, { signal });
  return res.status === 404 ? undefined : readJson<T>(res);
}

type Report = Record<string, unknown>;
async function report(id: string, name: string, signal: AbortSignal) {
  return (await optional<{ content: Report }>(`${runPath(id)}/artifacts/${name}`, signal))?.content;
}

export async function fetchReplayView(id: string, signal: AbortSignal): Promise<ReplayView> {
  const path = runPath(id);
  const view = await optional<ReplayView>(path + '/replay-view', signal);
  if (view) {
    if (view.run_id !== id || view.replay_view_version !== 'replay_view_v1') throw new Error('Unexpected replay version or run.');
    return view;
  }
  const rows = async <T>(name: string) =>
    (await optional<{ rows: T[] }>(path + '/artifacts/' + name, signal))?.rows ?? [];
  const [steps, flags, trace, failures, snapshots, reviews, summary, replay] = await Promise.all([
    rows<LegacyReplayStep>('replay_steps'), rows<ReplayFlag>('replay_flags'),
    rows<TraceFinding>('trace_findings'), rows<TraceFinding>('failure_findings'),
    apiGet<SnapshotIndex>(path + '/snapshots', signal),
    optional<{ queue: ReviewQueueItem[] }>(path + '/review/queue', signal),
    apiGet<ReviewSummary>(path + '/review/summary', signal), report(id, 'replay_report', signal),
  ]);
  return {
    schema_version: 'v1', replay_view_version: 'replay_view_v1', run_id: id,
    steps: steps.map(({ event, ...step }) => ({
      ...step, event_type: step.event_type ?? step.type ?? event?.type ?? 'UNKNOWN',
      event_seq: step.event_seq ?? step.seq ?? event?.seq, turn_index: step.turn_index ?? event?.turn_index,
      actor: step.actor ?? event?.actor, payload: step.payload ?? event?.payload ?? {},
    })),
    snapshots: snapshots.snapshots.map(s => s.name), queue: reviews?.queue ?? [],
    flagged_steps: flags.flatMap(flag => flag.step_index ?? []),
    trace, failures, summary, report: replay ?? {},
  };
}

export async function fetchDiff(id: string, signal: AbortSignal) {
  const [state, artifacts, diff, hashes] = await Promise.all(
    ['state_replay_report', 'artifact_replay_report', 'replay_diff', 'event_hashes'].map(name => report(id, name, signal))
  );
  return { state, artifacts, diff, hashes };
}

export async function fetchRunSnapshot(id: string, name: string, signal: AbortSignal) {
  const { content } = await apiGet<{ content: StateSnapshot }>(
    `${runPath(id)}/snapshots/${encodeURIComponent(name)}`, signal
  );
  if (content.run_id !== id || !Array.isArray(content.board) || !Array.isArray(content.players)) {
    throw new Error('Invalid snapshot for this run.');
  }
  return content;
}

export const addReviewQueueItem = (
  runId: string,
  body: {
    queue_item_id?: string;
    decision_id?: string | null;
    turn_index?: number | null;
    player_id?: string | null;
    model_id?: string | null;
    severity?: string | null;
    reason_for_review?: string | null;
    suggested_labels?: string[];
    reviewer_id?: string | null;
  }
): Promise<{ queue_item: ReviewQueueItem }> =>
  apiPost(`/runs/${encodeURIComponent(runId)}/review/queue`, body);

export const saveReviewLabel = (
  runId: string,
  body: {
    label_id?: string;
    queue_item_id?: string | null;
    reviewer_id?: string | null;
    selected_labels: string[];
    confidence?: number | null;
    notes?: string | null;
    adjudication_status?: string | null;
    gold_label?: boolean;
    evidence_references?: unknown[];
  }
): Promise<{ label: ReviewLabel; summary: ReviewSummary }> =>
  apiPost(`/runs/${encodeURIComponent(runId)}/review/labels`, body);

export const fetchBatches = (): Promise<BatchList> => apiGet('/batches');

export const fetchBatch = (batchId: string): Promise<BatchDetail> =>
  apiGet(`/batches/${encodeURIComponent(batchId)}`);

export const fetchBatchArtifacts = (batchId: string): Promise<BatchArtifactIndex> =>
  apiGet(`/batches/${encodeURIComponent(batchId)}/artifacts`);

export const fetchBatchArtifact = <T = unknown>(
  batchId: string,
  artifactName: string
): Promise<BatchArtifact<T>> =>
  apiGet(`/batches/${encodeURIComponent(batchId)}/artifacts/${encodeURIComponent(artifactName)}`);

export const fetchBatchModelCard = (batchId: string, cardId: string): Promise<BatchModelCard> =>
  apiGet(`/batches/${encodeURIComponent(batchId)}/model_cards/${encodeURIComponent(cardId)}`);

export type ResearchArtifactEntry = {
  name: string;
  path: string;
  exists: boolean;
  kind: 'json' | 'jsonl' | 'csv' | 'markdown' | 'text' | string;
};

export type CampaignListItem = {
  campaign_id: string;
  campaign_dir: string;
  run_count?: number | null;
  completed_run_count?: number | null;
  execution_status?: string | null;
  manifest_exists?: boolean;
};

export type CampaignDetail = {
  campaign_id: string;
  campaign_dir: string;
  manifest: Record<string, unknown>;
  config: Record<string, unknown>;
  leaderboard: Record<string, unknown>;
  statistics: Record<string, unknown>;
  baseline_comparison: Record<string, unknown>;
};

export type MicroResearchReportListItem = {
  report_id: string;
  report_dir: string;
  suite_id?: string | null;
  suite_family?: string | null;
  scenario_count?: number | null;
  joined_result_count?: number | null;
  human_label_count?: number | null;
};

export type MicroResearchReportDetail = {
  report_id: string;
  report_dir: string;
  micro_report: Record<string, unknown>;
  category_breakdown: Record<string, unknown>;
  counterfactual_report: Record<string, unknown>;
  safety_report: Record<string, unknown>;
  campaign_report: Record<string, unknown>;
  result_join: Record<string, unknown>;
  label_summary: Record<string, unknown>;
};

export type ResearchArtifact<T = unknown> = {
  artifact: string;
  kind: string;
  content?: T;
  rows?: T[];
  text?: string;
};

export const fetchCampaigns = (): Promise<{ campaigns: CampaignListItem[] }> => apiGet('/campaigns');

export const fetchCampaign = (campaignId: string): Promise<CampaignDetail> =>
  apiGet(`/campaigns/${encodeURIComponent(campaignId)}`);

export const fetchCampaignArtifacts = (campaignId: string): Promise<{ campaign_id: string; artifacts: ResearchArtifactEntry[] }> =>
  apiGet(`/campaigns/${encodeURIComponent(campaignId)}/artifacts`);

export const fetchCampaignArtifact = <T = unknown>(campaignId: string, artifactName: string): Promise<ResearchArtifact<T>> =>
  apiGet(`/campaigns/${encodeURIComponent(campaignId)}/artifacts/${encodeURIComponent(artifactName)}`);

export const fetchMicroResearchReports = (): Promise<{ reports: MicroResearchReportListItem[] }> =>
  apiGet('/micro/research-reports');

export const fetchMicroResearchReport = (reportId: string): Promise<MicroResearchReportDetail> =>
  apiGet(`/micro/research-reports/${encodeURIComponent(reportId)}`);

export const fetchMicroResearchArtifacts = (
  reportId: string
): Promise<{ report_id: string; artifacts: ResearchArtifactEntry[] }> =>
  apiGet(`/micro/research-reports/${encodeURIComponent(reportId)}/artifacts`);

export const fetchMicroResearchArtifact = <T = unknown>(reportId: string, artifactName: string): Promise<ResearchArtifact<T>> =>
  apiGet(`/micro/research-reports/${encodeURIComponent(reportId)}/artifacts/${encodeURIComponent(artifactName)}`);
