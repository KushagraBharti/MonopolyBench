import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildActivity, filterActivity, waitingDecisionId, providerReasoning, describeDecision } from '../src/domain/activity.ts'
import { formatEventCard } from '../src/domain/monopoly/formatters.ts'

const names = {
  player: id => ({ p1: 'Claude', p2: 'GPT', p3: 'Gemini' }[id] ?? id),
  space: i => i === 11 ? 'St. Charles Place' : `Space ${i}`,
  spaceKey: key => key,
  card: id => id,
}
const event = (seq, type, payload = {}, turn = 0, player = 'p1') => ({
  run_id: 'run-a', event_id: `e${seq}`, seq, turn_index: turn, ts_ms: 1000 - seq,
  actor: { kind: 'PLAYER', player_id: player }, type, payload,
})
const turns = events => buildActivity(events, names, 'run-a')
const rows = events => turns(events).flatMap(t => t.items)

test('reconnecting out of order preserves setup and turn zero, without duplicates or foreign events', () => {
  const dice = event(2, 'DICE_ROLLED', { d1: 1, d2: 1, is_double: true })
  const input = Object.freeze([
    event(4, 'TURN_STARTED', {}, 1), event(3, 'TURN_ENDED'), dice,
    event(1, 'TURN_STARTED'), event(0, 'GAME_STARTED'),
    { ...dice, seq: 5 }, { ...dice, event_id: 'retry' }, { ...event(6, 'GAME_STARTED'), run_id: 'foreign' },
  ])
  const timeline = turns(input)
  assert.deepEqual(timeline.map(t => [t.turnIndex, t.setup, t.ended]), [[0, true, false], [0, false, true], [1, false, false]])
  assert.deepEqual(timeline[1].items.map(i => i.eventIds), [['e2']])
})

test('a clipped auction can have a bidder and a winning bid without revealing the turn owner', () => {
  const sale = event(81, 'AUCTION_ENDED', { property_space: 'BALTIC_AVENUE', winner_player_id: 'p1', winning_bid: 60, reason: 'MAX_ACTIONS' }, 7)
  const [turn] = turns([
    event(80, 'LLM_DECISION_REQUESTED', { decision_id: 'auction', player_id: 'p3', decision_type: 'AUCTION_BID_DECISION' }, 7, 'p3'),
    sale,
  ])
  assert.deepEqual([turn.continued, turn.started, turn.playerId], [true, false, null])
  const outcome = turn.items[1]
  assert.match(outcome.text, /Claude won.*\$60/)
  assert.ok(outcome.details.some(line => /Max actions/.test(line)))
  const card = formatEventCard(sale)
  assert.ok(card.parts.some(p => p.playerId === 'p1'))
  assert.ok(card.parts.some(p => p.amount === 60))
})

test('chat retains repeated and legacy public messages while hiding private and blank entries', () => {
  const say = decision_id => ({ decision_id, player_id: 'p1', message: 'Same message' })
  const timeline = turns([
    event(1, 'LLM_PUBLIC_MESSAGE', say('a')), event(2, 'LLM_PUBLIC_MESSAGE', say('b')),
    event(3, 'LLM_PUBLIC_MESSAGE', say()), event(4, 'LLM_PUBLIC_MESSAGE', { ...say('empty'), message: '  ' }),
    event(5, 'LLM_PRIVATE_THOUGHT', { decision_id: 'c', player_id: 'p1', thought: 'private' }),
    event(6, 'LLM_PRIVATE_THOUGHT', { player_id: 'p2', thought: 'legacy private' }),
  ])
  assert.deepEqual(timeline[0].items.flatMap(i => i.eventIds), ['e1', 'e2', 'e3', 'e4', 'e5', 'e6'])
  assert.equal(timeline[0].items[5].thoughts[0].text, 'legacy private')
  const chat = filterActivity(timeline, 'chat')[0].items
  assert.deepEqual(chat.map(i => i.eventIds), [['e1'], ['e2'], ['e3']])
  assert.deepEqual(chat.map(i => i.messages?.[0]?.text ?? i.text), Array(3).fill('Same message'))
})

test('roll, move and purchase keep each event once in either payment order and stop at turn boundaries', () => {
  for (const before of [true, false]) {
    const [roll, buy, nextRoll, nextMove] = rows([
      event(1, 'DICE_ROLLED', { d1: 6, d2: 5 }), event(2, 'PLAYER_MOVED', { from: 0, to: 11 }),
      event(before ? 3 : 4, 'CASH_CHANGED', { player_id: 'p1', delta: -140, reason: 'buy_property' }),
      event(before ? 4 : 3, 'PROPERTY_PURCHASED', { player_id: 'p1', space_index: 11, price: 140 }),
      event(5, 'DICE_ROLLED', { d1: 1, d2: 2 }, 0, null), event(6, 'PLAYER_MOVED', { from: 1, to: 5 }, 1, 'p2'),
    ])
    assert.deepEqual(roll.eventIds, ['e1', 'e2'])
    assert.match(roll.text, /rolled 11.*St\. Charles Place/)
    assert.match(buy.text, /bought.*St\. Charles Place/)
    assert.deepEqual(buy.eventIds.toSorted(), ['e3', 'e4'])
    assert.deepEqual(nextRoll.eventIds, ['e5'])
    assert.equal(nextRoll.text, 'Rolled 3')
    assert.deepEqual(nextMove.eventIds, ['e6'])
  }
})

test('unknown future events retain a readable label and original payload', () => {
  const [unknown] = rows([event(1, 'FUTURE_ENGINE_EVENT', { fact: 'retained' })])
  assert.equal(unknown.label, 'Future engine event')
  assert.equal(unknown.payload.fact, 'retained')
})

test('counteroffer and acceptance identify the actual offer author', () => {
  const terms = { initiator_player_id: 'p1', counterparty_player_id: 'p2', offer: { cash: 100 }, request: { properties: ['BALTIC_AVENUE'] } }
  const trade = rows([event(1, 'TRADE_COUNTERED', terms, 0, 'p2'), event(2, 'TRADE_ACCEPTED', terms, 0, 'p1')])
  assert.equal(trade.length, 2)
  for (const item of trade) {
    assert.match(item.details[0], /GPT.*gives.*\$100/)
    assert.match(item.details[1], /Claude.*gives.*BALTIC_AVENUE/)
  }
})

test('an answer or game end clears the waiting indicator', () => {
  const request = event(1, 'LLM_DECISION_REQUESTED', { decision_id: 'a', player_id: 'p1', decision_type: 'PRE_ROLL' })
  assert.equal(waitingDecisionId(turns([request])), 'a')
  assert.equal(waitingDecisionId(turns([request, event(2, 'LLM_DECISION_RESPONSE', { decision_id: 'a', valid: true })])), null)
  assert.equal(waitingDecisionId(turns([request, event(2, 'GAME_ENDED', { winner_player_id: 'p1' })])), null)
})

test('provider reasoning is separate from public content, private tool fields and encrypted reasoning', () => {
  const read = message => providerReasoning({ choices: [{ message }] })
  assert.deepEqual(read({ content: 'public', tool_calls: [{ private_thought: 'private' }] }), { kind: 'none' })
  assert.deepEqual(read({ reasoning: 'provider' }), { kind: 'text', text: 'provider' })
  assert.deepEqual(read({ reasoning_details: [{ text: 'one' }, { summary: 'two' }] }), { kind: 'text', text: 'one\n\ntwo' })
  assert.deepEqual(read({ reasoning_details: [{ type: 'reasoning.encrypted', data: 'opaque' }] }), { kind: 'unreadable' })
})

test('only resolved actions count as applied, including an engine default after a failed attempt', () => {
  const action = { action: 'end_turn' }
  const failed = { attempts: [{ attempt_index: 0, error_reason: 'provider_unavailable' }] }
  const describe = (phase, final_action, fallback_used = false) =>
    describeDecision({ ...failed, summary: phase && { phase }, final_action, fallback_used }, null)
  for (const view of [
    describe(null, action), describe('decision_started'), describe('request_failed', action),
    describe('decision_started', action, true), describe('decision_resolved', null), describe('decision_resolved', undefined, true),
  ]) {
    assert.deepEqual([view.accepted, view.defaultActionApplied, view.finalAction], [false, false, null])
    assert.doesNotMatch(view.outcome, /engine applied|^Accepted/)
  }
  const resolved = describe('decision_resolved', action, true)
  assert.deepEqual([resolved.accepted, resolved.defaultActionApplied, resolved.finalAction], [false, true, 'end_turn'])
  assert.match(resolved.outcome, /engine applied its default action/)
})

test('a recovered model answer preserves per-attempt identity, including an unreported provider', () => {
  const sequence_meta = { returned_model: 'backup' }
  const view = describeDecision({
    summary: { phase: 'decision_resolved' }, final_action: { action: 'roll_dice' },
    attempts: [
      { attempt_index: 2, requested_model: 'backup', response_condition: 'fallback_without_private_thought', sequence_meta, response: { model: 'backup' } },
      { attempt_index: 0, requested_model: 'primary', sequence_meta, response: { model: 'original' } },
      { attempt_index: 1, requested_model: 'primary', sequence_meta, response: { error: 'unavailable' } },
    ],
  }, 'primary')
  assert.deepEqual([view.accepted, view.defaultActionApplied, view.retried, view.finalAction], [true, false, true, 'roll_dice'])
  assert.deepEqual(view.attempts.map(a => a.returnedModel), ['original', null, 'backup'])
  assert.deepEqual(view.attempts.map(a => a.usedFallbackModel), [false, false, true])
  assert.equal(view.attempts[2].withoutPrivateThought, true)
})
