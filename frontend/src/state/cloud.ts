import { create } from 'zustand'
import type { CloudCommit } from '@contracts/cloud'
import type { StateSnapshot, Event } from '@/net/contracts'

export type CloudView = { runId: string; snapshot: StateSnapshot | null; events: Event[]; commit: number; generation: number }
type CloudState = { views: Record<string, CloudView>; receive: (message: CloudCommit) => boolean }

export const MAX_PANEL_EVENTS = 500

/** First visit needs only the visible history. Reconnects resume every missing commit. */
export function liveQuery(view?: CloudView) {
  const cursor = view ? `after=${view.commit}&generation=${view.generation}` : `tail=${MAX_PANEL_EVENTS}`
  return `${cursor}&snapshots=changes`
}

/** A rejected envelope must not update any other panel's presentation state. */
export function mergeCloudView(previous: CloudView | undefined, message: CloudCommit): CloudView | undefined {
  if (typeof message.run_id !== 'string' || !message.run_id) return previous
  if (!Number.isSafeInteger(message.commit_seq) || message.commit_seq < 1 ||
      !Number.isSafeInteger(message.recovery_generation) || message.recovery_generation < 0) return previous
  if (message.snapshot !== null && message.snapshot?.run_id !== message.run_id) return previous
  if (!Array.isArray(message.events) || message.events.some(event =>
    event?.run_id !== message.run_id || !Number.isSafeInteger(event.seq) || event.seq < 0)) return previous
  if (previous) {
    if (previous.runId !== message.run_id || message.recovery_generation < previous.generation) return previous
    if (message.commit_seq !== previous.commit + 1) return previous
  }
  // A recovery reset changes the transport generation, never journal order.
  // Normalize overlap in the incoming slice without sorting the whole history.
  const history = previous?.events ?? []
  const last = history.at(-1)?.seq ?? -1
  const fresh = new Map<number, Event>()
  for (const event of message.events) if (event.seq > last) fresh.set(event.seq, event)
  const added = [...fresh.values()].sort((a, b) => a.seq - b.seq)
  const first = previous ? last + 1 : added[0]?.seq ?? 0
  if (added.some((event, index) => event.seq !== first + index)) return previous
  if (message.last_event_seq != null) {
    if (message.last_event_seq !== (added.at(-1)?.seq ?? last)) return previous
    if (!previous && added.length < Math.min(MAX_PANEL_EVENTS, message.last_event_seq + 1)) return previous
  }
  return {
    runId: message.run_id,
    snapshot: message.snapshot ?? previous?.snapshot ?? null,
    events: added.length ? history.concat(added).slice(-MAX_PANEL_EVENTS) : history,
    commit: message.commit_seq,
    generation: message.recovery_generation,
  }
}

export const useCloudStore = create<CloudState>(set => ({
  views: {},
  receive: message => {
    let accepted = false
    set(state => {
      const previous = state.views[message.job_id]
      const view = mergeCloudView(previous, message)
      if (!view || view === previous) return state
      accepted = true
      return { views: { ...state.views, [message.job_id]: view } }
    })
    return accepted
  },
}))
