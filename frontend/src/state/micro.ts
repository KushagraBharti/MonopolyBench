import type { MicroLeaderboard, MicroResult } from '@/net/contracts'
import type { MicroEvent } from '@/net/micro'

type ScenarioResponse = {
  status: 'running' | 'complete' | 'error'
  reasoning: string
  output: string
  scoreLabel?: string
}

type Output = {
  runState: 'idle' | 'running' | 'cancelled' | 'failed' | 'complete'
  responses: Record<string, ScenarioResponse>
  streamStatus?: string
  batchId?: string
  batchTotal?: number
  leaderboard?: MicroLeaderboard
  latestRun?: MicroResult
  error?: string
}

type Action = MicroEvent | { event: 'start' | 'cancel' | 'clear' } | { event: 'failed'; message: string }
export const emptyOutput: Output = { runState: 'idle', responses: {} }

// One record per reported scenario feeds both the card and the transcript.
function update(state: Output, id: string, patch: Partial<ScenarioResponse>) {
  const previous = state.responses[id] ?? { status: 'running', reasoning: '', output: '' }
  return { ...state, responses: { ...state.responses, [id]: { ...previous, ...patch } } }
}

export function microOutput(state: Output, action: Action): Output {
  switch (action.event) {
    case 'start': return { ...emptyOutput, runState: 'running' }
    case 'clear': return emptyOutput
    case 'cancel': return { ...state, runState: 'cancelled', streamStatus: undefined }
    case 'failed': return { ...state, runState: 'failed', streamStatus: undefined, error: action.message }
    case 'status': {
      const { wave_index, state: status, batch_id, task_count } = action.data
      return {
        ...state, streamStatus: wave_index ? `wave ${wave_index}` : status,
        batchId: batch_id ?? state.batchId, batchTotal: task_count ?? state.batchTotal,
      }
    }
    case 'scenario_started': return update(state, action.data.scenario_id, {})
    case 'llm_delta': {
      const { scenario_id: id, text, type } = action.data
      if (!id || !text) return state
      const previous = state.responses[id]
      if (type === 'reasoning_delta') return update(state, id, { reasoning: (previous?.reasoning ?? '') + text })
      const output = previous?.output ?? ''
      if (type === 'tool_name_delta') return update(state, id, { output: output + (output ? '\n' : '') + 'tool: ' + text })
      if (type === 'content_delta' || type === 'tool_arguments_delta' || type === 'raw_delta') {
        return update(state, id, { output: output + text })
      }
      return state
    }
    case 'scenario_error': return update(state, action.data.scenario_id, {
      status: 'error', output: action.data.message || 'Scenario failed.',
    })
    case 'scenario_result': return update(state, action.data.scenario_id, {
      status: 'complete', output: JSON.stringify(action.data.action, null, 2), scoreLabel: action.data.score.label,
    })
    case 'result': {
      const { scenario_id: id, outcome, score } = action.data
      const output = state.responses[id]?.output || JSON.stringify(outcome.action, null, 2)
      return update({ ...state, runState: 'complete', streamStatus: 'complete', latestRun: action.data }, id,
        { status: 'complete', output, scoreLabel: score.label })
    }
    case 'batch_result': return {
      ...state, runState: 'complete', streamStatus: 'complete',
      batchId: action.data.batch_id, leaderboard: action.data.leaderboard,
    }
    default: return state
  }
}
