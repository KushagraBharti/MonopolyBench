import { getApiBaseUrl } from '@/net/ws';
import { readJson } from './http';
import { cloudRequest } from '@/net/jobs';
import { hasFinalAction } from '@/domain/decisionOutcome';

export type DecisionSummary = {
  decision_id: string;
  turn_index: number | null;
  player_id?: string | null;
  decision_type?: string | null;
  retry_used?: boolean | null;
  fallback_used?: boolean | null;
  timestamp?: string | null;
  request_start_ms?: number | null;
  response_end_ms?: number | null;
  latency_ms?: number | null;
  phase?: string | null;
};

export type DecisionAttempt = {
  attempt_index: number;
  requested_model?: string | null;
  response_condition?: string | null;
  system_prompt?: string | null;
  user_payload?: unknown | null;
  tools?: unknown | null;
  response?: unknown | null;
  parsed_tool_call?: unknown | null;
  parsed_tool_calls?: unknown | null;
  validation_errors?: string[] | null;
  error_reason?: string | null;
  tool_action?: unknown | null;
  sequence_meta?: unknown | null;
};

export type DecisionBundle = {
  decision_id: string;
  summary: DecisionSummary | null;
  attempts: DecisionAttempt[];
  final_action?: unknown | null;
  retry_used?: boolean | null;
  fallback_used?: boolean | null;
  fallback_reason?: string | null;
  timing?: {
    request_start_ms?: number | null;
    response_end_ms?: number | null;
    latency_ms?: number | null;
  };
};

export type DecisionPage = { decisions: DecisionSummary[]; next_cursor?: number | null };

export const fetchDecisionList = async (runId: string, cursor: number, jobId?: string, signal?: AbortSignal): Promise<DecisionPage> => {
  if (jobId) {
    const decisions = await cloudRequest<DecisionSummary[]>(`/jobs/${encodeURIComponent(jobId)}/decisions?cursor=${cursor}`, undefined, signal);
    return { decisions, next_cursor: decisions.length === 50 ? cursor + 50 : null };
  }
  const res = await fetch(`${getApiBaseUrl()}/runs/${encodeURIComponent(runId)}/decisions?limit=300&cursor=${cursor}`, { signal });
  const data = await readJson<DecisionPage & { run_id?: string }>(res);
  if (data.run_id && data.run_id !== runId) throw new Error('The server returned a different run.');
  return data;
};

// Only resolved cloud decisions are immutable. The inspector and timeline
// share these records, never provisional attempts or failed requests.
const resolvedBundles = new Map<string, DecisionBundle>();

export const fetchDecisionBundle = async (
  runId: string,
  decisionId: string,
  jobId?: string,
  signal?: AbortSignal
): Promise<DecisionBundle> => {
  if (jobId) {
    const path = `/jobs/${encodeURIComponent(jobId)}/decisions/${encodeURIComponent(decisionId)}`;
    const bundle = resolvedBundles.get(path) ?? await cloudRequest<DecisionBundle>(path, undefined, signal);
    if (bundle.decision_id !== decisionId) throw new Error('The server returned a different decision.');
    if (hasFinalAction(bundle)) {
      resolvedBundles.delete(path);
      resolvedBundles.set(path, bundle);
      if (resolvedBundles.size > 128) resolvedBundles.delete(resolvedBundles.keys().next().value!);
    }
    return bundle;
  }
  const base = getApiBaseUrl();
  const res = await fetch(
    `${base}/runs/${encodeURIComponent(runId)}/decisions/${encodeURIComponent(decisionId)}`, { signal }
  );
  const bundle = await readJson<DecisionBundle>(res);
  if (bundle.decision_id !== decisionId) throw new Error('The server returned a different decision.');
  return bundle;
};
