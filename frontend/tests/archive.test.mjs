import assert from 'node:assert/strict'
import { test } from 'node:test'
import { costMetric, tokenMetric, scenarioResults, replayPass } from '../src/domain/archive.ts'

test('archived usage distinguishes a real zero, a partial subtotal and an unreported cost', () => {
  assert.deepEqual(costMetric({ totals: { cost: 0 } }), ['Cost (USD)', '$0.00'])
  assert.deepEqual(costMetric({ totals: { cost: 1 }, missing_cost_attempt_count: 2 }), ['Partial cost (USD)', '$1.00'])
  assert.deepEqual(costMetric({ cost_coverage: 'partial_or_missing', total_actual_cost: null, known_cost_subtotal: 0.00004 }),
    ['Partial cost (USD)', '$0.00004'])
  assert.deepEqual(costMetric({ total_cost: null, known_cost_subtotal: 0 }), ['Partial cost (USD)', '$0.00'])
  assert.deepEqual(costMetric({}), ['Cost (USD)', '—'])
  assert.deepEqual(tokenMetric({ totals: { total_tokens: 9 }, missing_usage_attempt_count: 1 }), ['Partial tokens', 9])
  assert.deepEqual(tokenMetric({ totals: { total_tokens: null }, known_token_subtotal: 0 }), ['Partial tokens', 0])
  assert.deepEqual(tokenMetric({ totals: { total_tokens: 0 } }), ['Reported tokens', 0])
})

test('historical cross-suite counts stay separate from results in the visible scenarios', () => {
  const scenarios = [{ scenario_id: 'missing' }]
  const report = { joined_result_count: 130, scenarios }
  assert.deepEqual(scenarioResults(report, {}), { rows: scenarios, count: undefined })
  const rows = Array.from({ length: 130 }, (_, i) => ({ scenario_id: String(i), result_count: i < 15 ? 1 : 0 }))
  const result = scenarioResults(report, { scenario_rows: rows })
  assert.equal(result.rows.at(-1).scenario_id, '129')
  assert.equal(result.count, 15)
})

test('a missing replay report is distinct from a failed replay and a partial pass', () => {
  assert.equal(replayPass({}, 'state'), '—')
  assert.equal(replayPass({ run_count: 0, pass_rate: 0, status_counts: {} }), '—')
  assert.equal(replayPass({ run_count: 2, pass_rate: 0, status_counts: { failed: 2 } }), '0 / 2 (0%)')
  assert.equal(replayPass({ run_count: 4, artifact_pass_rate: 0.75, artifact_status_counts: { passed: 3 } }, 'artifact'),
    '3 / 4 (75%)')
})
