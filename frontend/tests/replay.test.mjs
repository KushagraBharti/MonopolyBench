import { test } from 'node:test'
import assert from 'node:assert/strict'
import { checkpoint, filterSteps, locate, neighbors, requestFor, reviewOrder, selectedDecision } from '../src/domain/replay.ts'

test('a repeated legacy finding ID still opens the right queued evidence and decision checkpoint', () => {
  const steps = [
    { step_index: 0, event_seq: 0, turn_index: 0 },
    { step_index: 3, event_seq: 9, turn_index: 2, payload: { decision_id: 'a' } },
    { step_index: 4, event_seq: 10, turn_index: 2, decision_id: 'b', checkpoint: 'turn_0002_decision_0001.json' },
  ]
  const trace = [
    { finding_id: 't', event_seq_start: 0, turn_index: 0 },
    { finding_id: 't', event_seq_start: 10, event_seq_end: 999999999, turn_index: 2 },
  ]
  const item = { queue_item_id: 'review-1', turn_index: 2, finding_ids: ['t'] }
  const view = { steps, trace, failures: [], queue: [item] }
  assert.deepEqual(locate(view, item), { step: steps[2], item, finding: trace[1] })
  assert.equal(locate(view, trace[0]).item, undefined)
  assert.equal(locate(view, trace[1]).item, item)
  assert.equal(locate(view, { decision_id: 'a' }).step, steps[1])
  assert.equal(selectedDecision(locate(view, item)), 'b')
  const turnOnly = locate(view, { queue_item_id: 'turn-only', turn_index: 2 })
  assert.equal(turnOnly.step, steps[1])
  assert.equal(selectedDecision(turnOnly), undefined)
  assert.equal(selectedDecision(locate(view, { turn_index: 2, event_seq: 8 })), undefined)
  const names = ['turn_0000.json', 'turn_0002.json', 'turn_0002_decision_0001.json', 'turn_10000.json']
  assert.equal(checkpoint(names, steps[2]), names[2])
  assert.equal(checkpoint(names, { turn_index: 1 }), names[0])
  assert.equal(checkpoint(names, { turn_index: 10000 }), names[3])
  const filtered = filterSteps(view, 'Trace')
  assert.deepEqual(filtered, [steps[0], steps[2]])
  assert.equal(neighbors(filtered, steps[1]).next, steps[2])
  assert.equal(neighbors(filtered, steps[1]).prev, steps[0])
  assert.deepEqual(filterSteps(view, 'Failures'), [])
})

test('a manual review reopens the emitted effect with its recorded request, even after a sparse replay reload', () => {
  const request = { step_index: 5, event_type: 'LLM_DECISION_REQUESTED', event_seq: 8, decision_id: 'd' }
  const cash = { step_index: 9, event_type: 'CASH_CHANGED', event_seq: 12, request_step: 5 }
  const finding = { finding_id: 't', event_seq_start: 12, summary: 'p3 paid $600' }
  const view = { steps: [request, cash], queue: [], failures: [], trace: [{ ...finding, event_seq_start: 11 }, finding] }
  const row = { origin: 'manual', queue_item_id: 'q', event_seq: 12, decision_id: 'd', finding_ids: ['t'] }
  assert.deepEqual(locate(view, row), { step: cash, item: row, finding })
  assert.equal(requestFor(view, cash), request)
  assert.equal(selectedDecision({ step: cash }, request), 'd')
  const later = { ...row, queue_item_id: 'q2' }
  assert.deepEqual(reviewOrder([{}, row, later]), [later, row, {}])
})
