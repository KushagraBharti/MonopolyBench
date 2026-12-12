import type { ReplayView } from '@contracts/replay'
import type { ReviewQueueItem, TraceFinding } from '@contracts/artifacts'

export type Step = ReplayView['steps'][number]
export type Selection = {
  step?: Step
  item?: ReviewQueueItem
  finding?: TraceFinding
  snapshot?: string
}

export function decisionId(step?: Step) {
  const id = step?.decision_id ?? step?.payload?.decision_id
  return typeof id === 'string' ? id : undefined
}

export function requestFor(view: ReplayView, step?: Step) {
  const index = step?.request_step
  if (index == null) return
  const request = view.steps[index]?.step_index === index ? view.steps[index] : view.steps.find(s => s.step_index === index)
  if (request?.event_type === 'LLM_DECISION_REQUESTED') return request
}

export function selectedDecision({ item, finding, step }: Selection, request?: Step) {
  const explicit = item?.decision_id ?? finding?.decision_id
  if (explicit) return explicit
  // A turn-only review can navigate to the first event as context. That
  // event's decision is unrelated unless the finding actually links it.
  const seq = item?.event_seq ?? finding?.event_seq ?? finding?.event_seq_start
  if ((item || finding) && (seq == null || seq !== step?.event_seq)) return
  return decisionId(step) ?? decisionId(request)
}

export function checkpoint(snapshots: string[], step?: Step) {
  if (step?.checkpoint) return step.checkpoint
  const turn = step?.turn_index
  if (turn == null) return undefined
  let last: string | undefined
  for (const name of snapshots) {
    const number = Number(/^turn_(\d+)/.exec(name)?.[1])
    if (number === turn) return name
    if (number > turn) break
    last = name
  }
  return last
}

function linked(item: ReviewQueueItem, finding: TraceFinding) {
  // Some older traces repeat IDs. Match within the recorded turn and player.
  if (!finding.finding_id || (item.turn_index != null && item.turn_index !== finding.turn_index)) return false
  if (item.player_id && finding.player_id && item.player_id !== finding.player_id) return false
  if (item.decision_id && finding.decision_id && item.decision_id !== finding.decision_id) return false
  const seq = finding.event_seq ?? finding.event_seq_start
  if (item.event_seq != null && seq != null && item.event_seq !== seq) return false
  return item.finding_ids?.includes(finding.finding_id) || item.failure_ids?.includes(finding.finding_id)
}

export function locate(view: ReplayView, row: ReviewQueueItem | TraceFinding): Selection {
  const queued = 'queue_item_id' in row
  const finding = queued
    ? view.failures.find(f => linked(row, f)) ?? view.trace.find(f => linked(row, f))
    : row
  const item = queued ? row : view.queue.find(q => linked(q, row))
  const seq = item?.event_seq ?? finding?.event_seq ?? finding?.event_seq_start
  const decision = row.decision_id ?? finding?.decision_id ?? item?.decision_id
  const turn = row.turn_index ?? finding?.turn_index ?? item?.turn_index
  const match = seq != null ? view.steps.find(s => s.event_seq === seq) : undefined
  const recorded = decisionId(match) ?? decisionId(requestFor(view, match))
  const step = (decision && recorded && recorded !== decision ? undefined : match)
    ?? (decision ? view.steps.find(s => decisionId(s) === decision) : undefined)
    ?? (turn != null ? view.steps.find(s => s.turn_index === turn) : undefined)
  return { step, item, finding }
}

export function reviewOrder(rows: ReviewQueueItem[]) {
  const manual = rows.filter(row => row.origin === 'manual').reverse()
  return [...manual, ...rows.filter(row => row.origin !== 'manual')]
}

export const modes = ['All', 'Important', 'Trace', 'Failures', 'Trades', 'Auctions', 'Bankruptcy', 'Model'] as const
export type Mode = typeof modes[number]

export function filterSteps({ steps, trace, failures, flagged_steps }: ReplayView, mode: Mode) {
  switch (mode) {
    case 'Important': {
      const flagged = new Set(flagged_steps)
      return steps.filter(s => flagged.has(s.step_index))
    }
    case 'Trace':
    case 'Failures': {
      // Walk only recorded events, even with an incomplete or very long range.
      const ranges = (mode === 'Trace' ? trace : failures).flatMap(f => {
        const start = f.event_seq ?? f.event_seq_start
        return start == null ? [] : [{ start, end: f.event_seq ?? f.event_seq_end ?? start }]
      }).sort((a, b) => a.start - b.start)
      let i = 0
      return steps.filter(({ event_seq: seq }) => {
        if (seq == null) return false
        while (i < ranges.length && ranges[i].end < seq) i++
        return i < ranges.length && ranges[i].start <= seq
      })
    }
    case 'Trades': return steps.filter(s => s.event_type.startsWith('TRADE_'))
    case 'Auctions': return steps.filter(s => s.event_type.startsWith('AUCTION_'))
    case 'Bankruptcy': return steps.filter(s => String(s.payload?.reason).includes('BANKRUPTCY'))
    case 'Model': return steps.filter(s => s.event_type.startsWith('LLM_'))
    case 'All': return steps
  }
}

export function neighbors(rows: Step[], step?: Step) {
  const index = step?.step_index ?? -1
  const next = rows.findIndex(s => s.step_index > index)
  const at = next < 0 ? rows.length : next
  const current = rows[at - 1]?.step_index === index
  return { prev: rows[at - (current ? 2 : 1)], next: rows[at], at: current ? at - 1 : at }
}
