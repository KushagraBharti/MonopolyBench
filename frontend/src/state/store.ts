import { create } from 'zustand'

import type { Event, StateSnapshot } from '@/net/contracts'
import type { ConnectionStatus } from '@/net/ws'

type ConnectionState = {
  status: ConnectionStatus
  lastError?: string
}

export type RunStatusPlayer = {
  player_id: string
  name: string
  model_display_name: string
  openrouter_model_id: string
  reasoning?: {
    effort?: string
  }
}

export type RunStatus = {
  runId: string | null
  turnIndex: number | null
  running: boolean
  paused?: boolean
  connectedClients?: number
  players?: RunStatusPlayer[]
  lastUpdatedAt?: number
}

export type UiState = {
  deedHighlight: number | null
  eventHighlight: number[] | null
}

export type InspectorTab = 'snapshot' | 'last' | 'stream' | 'raw' | 'llm_io'

export type InspectorFocus = {
  decisionId?: string
  eventId?: string
} | null

export type StoreState = {
  connection: ConnectionState
  runStatus: RunStatus
  snapshot: StateSnapshot | null
  previousSnapshot: StateSnapshot | null
  events: Event[]
  ui: UiState
  inspectorOpen: boolean
  inspectorTab: InspectorTab
  inspectorFocus: InspectorFocus
  llmIoSelectedDecisionId: string | null
  llmIoSelectedAttempt: number | null
  llmIoCompareMode: boolean
  llmIoCompareAttemptA: number | null
  llmIoCompareAttemptB: number | null
  stoppedRunId: string | null
  logResetId: number
  setStatus: (status: ConnectionStatus, error?: string) => void
  setSnapshot: (snapshot: StateSnapshot) => void
  pushEvent: (event: Event) => void
  setRunStatus: (status: Partial<RunStatus>) => void
  setDeedHighlight: (index: number | null) => void
  setEventHighlight: (indices: number[] | null) => void
  setInspectorOpen: (open: boolean) => void
  setInspectorTab: (tab: InspectorTab) => void
  setInspectorFocus: (focus: InspectorFocus) => void
  setLlmIoSelectedDecisionId: (decisionId: string | null) => void
  setLlmIoSelectedAttempt: (attempt: number | null) => void
  setLlmIoCompareMode: (enabled: boolean) => void
  setLlmIoCompareAttempts: (attemptA: number | null, attemptB: number | null) => void
  resetLogs: (stoppedRunId?: string | null) => void
}

const MAX_EVENTS = 200
const clearedView = {
  snapshot: null,
  previousSnapshot: null,
  events: [],
  ui: { deedHighlight: null, eventHighlight: null },
  inspectorOpen: false,
  inspectorTab: 'snapshot' as const,
  inspectorFocus: null,
  llmIoSelectedDecisionId: null,
  llmIoSelectedAttempt: null,
  llmIoCompareMode: false,
  llmIoCompareAttemptA: null,
  llmIoCompareAttemptB: null,
}

export const useGameStore = create<StoreState>((set) => ({
  ...clearedView,
  connection: { status: 'connecting' },
  runStatus: {
    runId: null,
    turnIndex: null,
    running: false,
    paused: false,
    connectedClients: 0,
    players: [],
  },
  stoppedRunId: null,
  logResetId: 0,
  setStatus: (status, error) => set({ connection: { status, lastError: error } }),
  setSnapshot: snapshot => set(state => {
    const previous = state.snapshot
    if (state.stoppedRunId === snapshot.run_id || snapshot === previous) return state
    if (previous && (snapshot.run_id !== previous.run_id || (previous.turn_index > 0 && snapshot.turn_index === 0))) {
      return { ...clearedView, snapshot, logResetId: state.logResetId + 1 }
    }
    return { previousSnapshot: previous, snapshot }
  }),
  pushEvent: event => set(state => {
    if (state.stoppedRunId === event.run_id) return state
    // The local runner sends the initial snapshot before a new run's events.
    if (state.snapshot && state.snapshot.run_id !== event.run_id) return state
    if (state.events.some(previous => previous.event_id === event.event_id)) return state
    const events = event.type === 'GAME_STARTED' ? [event] : [event, ...state.events]
    if (events.length > MAX_EVENTS) events.pop()
    return { events }
  }),
  setRunStatus: (status) =>
    set((state) => {
      const nextRunStatus = {
        ...state.runStatus,
        ...status,
        lastUpdatedAt: Date.now(),
      }
      const nextRunning = nextRunStatus.running
      const nextRunId = nextRunStatus.runId
      return {
        runStatus: nextRunStatus,
        stoppedRunId:
          nextRunning && nextRunId && nextRunId !== state.stoppedRunId ? null : state.stoppedRunId,
      }
    }),
  setDeedHighlight: deedHighlight => set(state => ({ ui: { ...state.ui, deedHighlight } })),
  setEventHighlight: eventHighlight => set(state => ({ ui: { ...state.ui, eventHighlight } })),
  setInspectorOpen: inspectorOpen => set({ inspectorOpen, inspectorFocus: null }),
  setInspectorTab: inspectorTab => set({ inspectorTab }),
  setInspectorFocus: inspectorFocus => set({
    inspectorFocus,
    inspectorOpen: Boolean(inspectorFocus),
    inspectorTab: inspectorFocus?.decisionId ? 'llm_io' : 'stream',
    llmIoSelectedDecisionId: inspectorFocus?.decisionId ?? null,
  }),
  setLlmIoSelectedDecisionId: llmIoSelectedDecisionId => set({ llmIoSelectedDecisionId }),
  setLlmIoSelectedAttempt: llmIoSelectedAttempt => set({ llmIoSelectedAttempt }),
  setLlmIoCompareMode: llmIoCompareMode => set({ llmIoCompareMode }),
  setLlmIoCompareAttempts: (llmIoCompareAttemptA, llmIoCompareAttemptB) =>
    set({ llmIoCompareAttemptA, llmIoCompareAttemptB }),
  // Cloud navigation clears presentation state without suppressing a revisited run.
  resetLogs: stoppedRunId => set(state => ({
    ...clearedView,
    stoppedRunId: stoppedRunId === undefined ? state.runStatus.runId ?? state.snapshot?.run_id ?? null : stoppedRunId,
    logResetId: state.logResetId + 1,
  })),
}))
