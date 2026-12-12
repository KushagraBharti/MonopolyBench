import { getApiBaseUrl, readOnlyCloud } from './ws.ts'
import type { LegalAction, MicroCatalog, MicroLeaderboard, MicroResult, MicroRunReview, MicroScenario, MicroSuite } from '@/net/contracts'
import { readJson } from './http.ts'

type MicroAction = MicroResult['outcome']['action']
type ScenarioRequest = {
  scenario_id: string
  openrouter_model_id?: string | null
  name?: string | null
  reasoning?: { effort?: string } | null
  prompt_condition?: MicroResult['prompt_condition']
}
type BatchRequest = {
  suite_id?: string
  openrouter_model_ids?: string[]
  prompt_condition?: MicroResult['prompt_condition']
  reasoning?: { effort?: string } | null
  scenario_ids?: string[] | null
}
type ScenarioResult = { run_id: string; result?: MicroResult }
type BatchResult = { batch_id: string; leaderboard: MicroLeaderboard }

type SavedRun = {
  run_id: string
  result: MicroResult
  decision_bundle: { attempts?: { validation_errors?: string[] }[] } | null
  artifact_paths: { result: string; summary: string; prompts: string[] }
}

export async function fetchMicroScenarios(apiBase = getApiBaseUrl(), signal?: AbortSignal) {
  const url = `${apiBase}/micro/scenarios?view=cards${readOnlyCloud ? '' : '&preflight=true'}`
  return readJson<Omit<MicroCatalog, 'suite_ids'> & { suite_ids?: string[] }>(await fetch(url, { signal }))
}

export async function fetchMicroScenario(id: string, signal: AbortSignal) {
  const response = await fetch(`${getApiBaseUrl()}/micro/scenarios/${encodeURIComponent(id)}`, { signal })
  const scenario = await readJson<MicroScenario>(response)
  if (scenario.scenario_id !== id) throw new Error('The server returned a different scenario.')
  return scenario
}

export const fetchMicroCatalog = async (apiBase = getApiBaseUrl(), signal?: AbortSignal): Promise<MicroCatalog> => {
  const { suite_ids, ...catalog } = await fetchMicroScenarios(apiBase, signal)
  if (suite_ids) return { ...catalog, suite_ids }
  // Older servers ignore the cards query and list suites separately.
  const { suites } = await readJson<{ suites: MicroSuite[] }>(await fetch(`${apiBase}/micro/suites`, { signal }))
  return { ...catalog, suite_ids: suites.map(suite => suite.suite_id) }
}

// Older servers send the result without the optional review fields.
export async function fetchMicroRun(runId: string, signal: AbortSignal) {
  const response = await fetch(`${getApiBaseUrl()}/micro/runs/${encodeURIComponent(runId)}`, { signal })
  const run = await readJson<SavedRun>(response)
  if (run.run_id !== runId || run.result.run_id !== runId) throw new Error('The server returned a different run.')
  return run
}

export async function fetchMicroReview(runId: string, signal: AbortSignal): Promise<MicroRunReview> {
  const { decision_bundle, artifact_paths } = await fetchMicroRun(runId, signal)
  return {
    schema_version: 'v1',
    validation_errors: decision_bundle?.attempts?.flatMap(attempt => attempt.validation_errors ?? []) ?? [],
    result_path: artifact_paths.result,
    summary_path: artifact_paths.summary,
    prompt_count: artifact_paths.prompts.length,
  }
}

const post = (url: string, payload: ScenarioRequest | BatchRequest, signal?: AbortSignal) =>
  fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(url.endsWith('/stream') ? { Accept: 'text/event-stream' } : {}) },
    body: JSON.stringify(payload),
    signal,
  })

export async function runMicroScenario(payload: ScenarioRequest, apiBase = getApiBaseUrl()) {
  const run = await readJson<{ run_id: string; result: MicroResult; review?: MicroRunReview }>(
    await post(`${apiBase}/micro/run?view=review`, payload))
  if (!run.result || run.result.run_id !== run.run_id || run.result.scenario_id !== payload.scenario_id) {
    throw new Error('The server returned a different scenario result.')
  }
  return run
}

export const runMicroBatch = async (payload: BatchRequest, apiBase = getApiBaseUrl()): Promise<BatchResult> =>
  readJson(await post(`${apiBase}/micro/batches`, payload))

type MicroStreamEvent =
  | { event: 'status'; data: { state: string } }
  | { event: 'llm_delta'; data: { type: string; text?: string; scenario_id?: string; model?: string | null } }
  | { event: 'result'; data: ScenarioResult }
  | { event: 'error'; data: { message?: string } }

type MicroBatchStreamEvent =
  | {
      event: 'status'
      data: {
        state: string
        batch_id?: string
        scenario_count?: number
        task_count?: number
        parallel_limit?: number
        wave_index?: number
        wave_size?: number
        wave_scenario_ids?: string[]
        completed_count?: number
      }
    }
  | { event: 'llm_delta'; data: { type: string; text?: string; scenario_id: string; model?: string | null } }
  | { event: 'scenario_started'; data: { scenario_id: string; model?: string | null } }
  | {
      event: 'scenario_result'
      data: {
        scenario_id: string
        model: string
        run_id: string
        action: MicroAction
        score: MicroResult['score']
        retry_used: boolean
        fallback_used: boolean
        latency_ms?: number | null
      }
    }
  | { event: 'batch_result'; data: BatchResult }
  | { event: 'scenario_error'; data: { scenario_id?: string; model?: string | null; message?: string } }
  | { event: 'error'; data: { message?: string; batch_id?: string } }

// A transport chunk can cut a JSON string, a Unicode code point or a CRLF in half.
// Keep one decoder and one unfinished block, even for long multi-scenario streams.
async function* microEvents<T>(response: Response): AsyncGenerator<T> {
  if (!response.ok) await readJson(response)
  if (!response.body) throw new Error('No stream received.')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      const blocks = buffer.split(/\r?\n\r?\n/)
      buffer = done ? '' : blocks.pop() ?? ''
      for (const block of blocks) {
        const lines = block.split(/\r?\n/)
        const event = lines.find(line => line.startsWith('event:'))?.slice(6).trim()
        const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trim()).join('\n')
        if (event && data) yield { event, data: JSON.parse(data) } as T
      }
      if (done) break
    }
  } finally {
    // The result is final. A dropped connection before the trailing status must not lose it.
    void reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

export const runMicroScenarioStream = async (
  payload: ScenarioRequest,
  handlers: {
    onDelta?: (event: Extract<MicroStreamEvent, { event: 'llm_delta' }>['data']) => void
    onStatus?: (event: Extract<MicroStreamEvent, { event: 'status' }>['data']) => void
    signal?: AbortSignal
  } = {},
  apiBase = getApiBaseUrl()
): Promise<ScenarioResult> => {
  const response = await post(`${apiBase}/micro/run/stream`, payload, handlers.signal)
  for await (const { event, data } of microEvents<MicroStreamEvent>(response)) {
    switch (event) {
      case 'llm_delta': handlers.onDelta?.(data); break
      case 'status': handlers.onStatus?.(data); break
      case 'result': return data
      case 'error': throw new Error(data.message || 'Micro stream failed.')
    }
  }
  throw new Error('Micro stream ended without a result.')
}

export const runMicroBatchStream = async (
  payload: BatchRequest,
  handlers: {
    onDelta?: (event: Extract<MicroBatchStreamEvent, { event: 'llm_delta' }>['data']) => void
    onStatus?: (event: Extract<MicroBatchStreamEvent, { event: 'status' }>['data']) => void
    onScenarioStarted?: (event: Extract<MicroBatchStreamEvent, { event: 'scenario_started' }>['data']) => void
    onScenarioResult?: (event: Extract<MicroBatchStreamEvent, { event: 'scenario_result' }>['data']) => void
    onScenarioError?: (event: Extract<MicroBatchStreamEvent, { event: 'scenario_error' }>['data']) => void
    signal?: AbortSignal
  } = {},
  apiBase = getApiBaseUrl()
): Promise<BatchResult> => {
  const response = await post(`${apiBase}/micro/batches/stream`, payload, handlers.signal)
  for await (const { event, data } of microEvents<MicroBatchStreamEvent>(response)) {
    switch (event) {
      case 'llm_delta': handlers.onDelta?.(data); break
      case 'status': handlers.onStatus?.(data); break
      case 'scenario_started': handlers.onScenarioStarted?.(data); break
      case 'scenario_result': handlers.onScenarioResult?.(data); break
      case 'scenario_error': handlers.onScenarioError?.(data); break
      case 'batch_result': return data
      case 'error': throw new Error(data.message || 'Micro batch stream failed.')
    }
  }
  throw new Error('Micro batch stream ended without a result.')
}

export const legalActionArgKeys = (action: LegalAction): string[] => {
  const schema = action.args_schema as { properties?: Record<string, unknown> }
  const properties = schema.properties
  if (!properties || typeof properties !== 'object') {
    return []
  }
  return Object.keys(properties)
}
