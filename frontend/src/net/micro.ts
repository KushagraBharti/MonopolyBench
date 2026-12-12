import { getApiBaseUrl } from './ws.ts'
import type { LegalAction, MicroCatalog, MicroLeaderboard, MicroResult, MicroScenario, MicroSuite } from '@/net/contracts'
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

type MicroDecisionBundle = {
  final_action?: MicroAction | null
  attempts?: { validation_errors?: string[] }[]
}

type MicroRunSummary = {
  scenario_id: string
  prompt_condition?: string
  player: {
    openrouter_model_id: string
    reasoning?: { effort?: string } | null
  }
  result: {
    retry_used: boolean
    fallback_used: boolean
    latency_ms?: number | null
    score?: MicroResult['score']
  }
}

export type MicroRunDetail = {
  run_id: string
  summary: MicroRunSummary
  scenario: MicroScenario
  result?: MicroResult
  decision_bundle: MicroDecisionBundle | null
  artifact_paths?: { result: string; summary: string; prompts: string[] }
}

export const fetchMicroScenarios = async (apiBase = getApiBaseUrl(), signal?: AbortSignal) =>
  readJson<MicroCatalog | { scenarios: MicroCatalog['scenarios']; suite_ids?: undefined }>(
    await fetch(`${apiBase}/micro/scenarios?view=cards`, { signal }))

export async function fetchMicroScenario(id: string, signal: AbortSignal) {
  const response = await fetch(`${getApiBaseUrl()}/micro/scenarios/${encodeURIComponent(id)}`, { signal })
  const scenario = await readJson<MicroScenario>(response)
  if (scenario.scenario_id !== id) throw new Error('The server returned a different scenario.')
  return scenario
}

export const fetchMicroCatalog = async (apiBase = getApiBaseUrl(), signal?: AbortSignal) => {
  const { scenarios, suite_ids } = await fetchMicroScenarios(apiBase, signal)
  if (suite_ids) return { scenarios, suiteIds: suite_ids }
  // Older servers ignore the cards query and list suites separately.
  const { suites } = await readJson<{ suites: MicroSuite[] }>(await fetch(`${apiBase}/micro/suites`, { signal }))
  return { scenarios, suiteIds: suites.map(suite => suite.suite_id) }
}

export const fetchMicroRun = async (runId: string, apiBase = getApiBaseUrl()): Promise<MicroRunDetail> =>
  readJson(await fetch(`${apiBase}/micro/runs/${encodeURIComponent(runId)}`))

const post = (url: string, payload: ScenarioRequest | BatchRequest, signal?: AbortSignal) =>
  fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(url.endsWith('/stream') ? { Accept: 'text/event-stream' } : {}) },
    body: JSON.stringify(payload),
    signal,
  })

export const runMicroScenario = async (payload: ScenarioRequest, apiBase = getApiBaseUrl()): Promise<ScenarioResult> =>
  readJson(await post(`${apiBase}/micro/run`, payload))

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
  let result: ScenarioResult | undefined
  for await (const { event, data } of microEvents<MicroStreamEvent>(response)) {
    switch (event) {
      case 'llm_delta': handlers.onDelta?.(data); break
      case 'status': handlers.onStatus?.(data); break
      case 'result': result = data; break
      case 'error': throw new Error(data.message || 'Micro stream failed.')
    }
  }
  if (!result) throw new Error('Micro stream ended without a result.')
  return result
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
  let result: BatchResult | undefined
  for await (const { event, data } of microEvents<MicroBatchStreamEvent>(response)) {
    switch (event) {
      case 'llm_delta': handlers.onDelta?.(data); break
      case 'status': handlers.onStatus?.(data); break
      case 'scenario_started': handlers.onScenarioStarted?.(data); break
      case 'scenario_result': handlers.onScenarioResult?.(data); break
      case 'scenario_error': handlers.onScenarioError?.(data); break
      case 'batch_result': result = data; break
      case 'error': throw new Error(data.message || 'Micro batch stream failed.')
    }
  }
  if (!result) throw new Error('Micro batch stream ended without a result.')
  return result
}

export const legalActionArgKeys = (action: LegalAction): string[] => {
  const schema = action.args_schema as { properties?: Record<string, unknown> }
  const properties = schema.properties
  if (!properties || typeof properties !== 'object') {
    return []
  }
  return Object.keys(properties)
}
