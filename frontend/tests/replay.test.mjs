import { test } from 'node:test'
import assert from 'node:assert/strict'
import { checkpoint, filterSteps, locate, neighbors, selectedDecision } from '../src/domain/replay.ts'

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
