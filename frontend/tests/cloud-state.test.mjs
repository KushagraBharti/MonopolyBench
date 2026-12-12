import assert from 'node:assert/strict'
import { test } from 'node:test'
import { budgetLabel, parseBudget } from '../src/domain/spend.ts'
import { liveQuery, mergeCloudView, useCloudStore } from '../src/state/cloud.ts'
import { useGameStore } from '../src/state/store.ts'

const event = (seq, run_id = 'run-a') => ({ seq, run_id, event_id: `e${seq}`, type: 'TURN_STARTED', payload: {} })
const message = (overrides = {}) => ({ job_id: 'job-a', run_id: 'run-a', commit_seq: 5, recovery_generation: 0, reset: false, snapshot: { run_id: 'run-a', turn_index: 2 }, events: [event(1)], ...overrides })

test('only a blank spend pause opts out and review preserves sub-cent thresholds', () => {
  assert.deepEqual(parseBudget('  '), { value: null, problem: '' })
  for (const invalid of ['$', '0', '-2', '0x10', '1,200', '1e400']) assert.ok(parseBudget(invalid).problem, invalid)
  for (const [text, amount] of [['$ 1.125', 1.125], ['.0005', 0.0005], ['2e-2', 0.02], ['1.50', 1.5]]) {
    assert.deepEqual(parseBudget(text), { value: amount, problem: '' })
    assert.equal(parseBudget(budgetLabel(amount)).value, amount)
  }
})

test('a new run clears stale highlights and inspector evidence, and Stop rejects late updates', () => {
  const game = useGameStore.getState()
  const snapshot = { run_id: 'run-b', turn_index: 0 }
  game.setSnapshot(message().snapshot)
  game.pushEvent(event(1))
  game.setDeedHighlight(6)
  game.setInspectorFocus({ decisionId: 'old' })
  game.selectDecisionPage([{ decision_id: 'new' }])
  assert.equal(useGameStore.getState().llmIoSelectedDecisionId, 'old')
  game.setLlmIoSelectedDecisionId('new')
  assert.equal(useGameStore.getState().inspectorFocus, null)
  game.setSnapshot(snapshot)
  const next = useGameStore.getState()
  assert.equal(next.ui.deedHighlight, null)
  assert.equal(next.llmIoSelectedDecisionId, null)
  assert.equal(next.previousSnapshot, null)
  assert.deepEqual(next.events, [])
  // A fresh JSON copy after polling or a metadata-only commit is still
  // the same board. A move during the same turn is a different position.
  const move = { ...snapshot, players: [{ cash: 100 }] }
  game.setSnapshot(move)
  game.setSnapshot(structuredClone(move))
  assert.equal(useGameStore.getState().previousSnapshot, snapshot)
  game.setSnapshot({ ...move, players: [{ cash: 90 }] })
  assert.equal(useGameStore.getState().previousSnapshot, move)
  game.pushEvent(event(1, 'run-b'))
  game.pushEvent(event(1, 'run-b'))
  game.pushEvent(event(2, 'run-a'))
  assert.deepEqual(useGameStore.getState().events, [event(1, 'run-b')])
  game.resetLogs()
  game.setSnapshot(snapshot)
  game.pushEvent(event(2, 'run-b'))
  assert.equal(useGameStore.getState().snapshot, null)
  assert.deepEqual(useGameStore.getState().events, [])
})

test('first visit bounds oversized history, then reconnect and recovery retain the board and every new event', () => {
  assert.equal(new URLSearchParams(liveQuery()).get('tail'), '500')
  const initial = mergeCloudView(undefined, message({ events: Array.from({ length: 600 }, (_, i) => event(599 - i)) }))
  assert.deepEqual([initial.events.length, initial.events[0].seq, initial.events.at(-1).seq], [500, 100, 599])
  const next = mergeCloudView(initial, message({ commit_seq: 6, snapshot: null, events: [event(601), event(599), event(600)] }))
  const recovered = mergeCloudView(next, message({ commit_seq: 7, recovery_generation: 1, reset: true, snapshot: null, events: [event(602)] }))
  assert.equal(recovered.snapshot, initial.snapshot)
  assert.deepEqual(recovered.events.slice(-4).map(e => e.seq), [599, 600, 601, 602])
  assert.deepEqual(Object.fromEntries(new URLSearchParams(liveQuery(recovered))), { after: '7', generation: '1', snapshots: 'changes' })
  // An incomplete delivery must leave the reconnect URL on the last verified commit.
  const resumed = { commit_seq: 8, recovery_generation: 1, last_event_seq: 604, events: [event(603), event(604)] }
  for (const damage of [{ events: [] }, { events: [event(604)] }, { last_event_seq: 605 }, { commit_seq: 9 }]) {
    assert.equal(mergeCloudView(recovered, message({ ...resumed, ...damage })), recovered)
  }
  const complete = mergeCloudView(recovered, message(resumed))
  assert.deepEqual(complete.events.slice(-3).map(e => e.seq), [602, 603, 604])
  const receipt = mergeCloudView(complete, message({ ...resumed, commit_seq: 9, events: [], snapshot: null }))
  assert.equal(new URLSearchParams(liveQuery(receipt)).get('after'), '9')
  assert.equal(receipt.snapshot, complete.snapshot)
  assert.deepEqual(receipt.events, complete.events)
  assert.equal(mergeCloudView(undefined, message({ last_event_seq: 1, events: [] })), undefined)
})

test('stale commits, older generations and foreign data never update either job panel', () => {
  useCloudStore.setState({ views: {} })
  const { receive } = useCloudStore.getState()
  const first = message({ recovery_generation: 2 })
  assert.equal(receive(first), true)
  assert.equal(receive(message({ job_id: 'job-b', run_id: 'run-b', snapshot: { run_id: 'run-b' }, events: [] })), true)
  const { views } = useCloudStore.getState()
  assert.equal(views['job-a'].runId, 'run-a')
  assert.equal(views['job-b'].runId, 'run-b')
  for (const change of [
    { commit_seq: 5 }, { commit_seq: 4, recovery_generation: 3 },
    { commit_seq: 999, recovery_generation: 1, reset: true },
    { snapshot: { run_id: 'run-b' } }, { snapshot: undefined }, { events: [event(2, 'run-b')] },
    { run_id: 'run-b', snapshot: null, events: [] },
  ]) {
    assert.equal(receive({ ...first, commit_seq: 6, ...change }), false, JSON.stringify(change))
    assert.equal(useCloudStore.getState().views, views)
  }
})
