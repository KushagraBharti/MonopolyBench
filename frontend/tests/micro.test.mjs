import assert from 'node:assert/strict'
import { test } from 'node:test'
import { fetchMicroCatalog, streamMicro } from '../src/net/micro.ts'
import { emptyOutput, microOutput } from '../src/state/micro.ts'

const api = 'http://localhost'

test('compact catalogs need one request and old servers still supply all suite choices', async t => {
  const scenarios = [{ scenario_id: 'a' }, { scenario_id: 'b' }]
  const ids = ['micro-v1', 'another']
  let legacy = false
  const request = t.mock.method(globalThis, 'fetch', async url => {
    if (url === api + '/micro/suites') return Response.json({ suites: ids.map(suite_id => ({ suite_id })) })
    assert.equal(url, api + '/micro/scenarios?view=cards&preflight=true')
    return Response.json(legacy ? { scenarios } : { scenarios, suite_ids: ids })
  })
  assert.deepEqual(await fetchMicroCatalog(api), { scenarios, suite_ids: ids })
  assert.equal(request.mock.callCount(), 1)
  legacy = true
  assert.deepEqual(await fetchMicroCatalog(api), { scenarios, suite_ids: ids })
})

async function run(request) {
  let output = microOutput(emptyOutput, { event: 'start' })
  try {
    for await (const event of streamMicro(request, new AbortController().signal, api)) output = microOutput(output, event)
    return output
  } catch (error) {
    return microOutput(output, { event: 'failed', message: error.message })
  }
}

test('fragmented Unicode and the final action survive a stream ending with only a saved run ID', async t => {
  const result = { run_id: 'one', scenario_id: 'a', outcome: { action: { action: 'buy' } }, score: { label: 'ok' } }
  const bytes = new TextEncoder().encode(
    ': keep-alive\r\n\r\nevent: status\r\ndata: {"state":"started"}\r\n\r\n' +
    'event: llm_delta\ndata: {"type":"reasoning_delta",\ndata: "text":"☃"}\n\n' +
    'event: result\ndata: {"run_id":"one"}'
  )
  t.mock.method(globalThis, 'fetch', async url => {
    if (url === api + '/micro/runs/one') return Response.json({ run_id: 'one', result })
    assert.equal(url, api + '/micro/run/stream')
    return new Response(new ReadableStream({
      start(controller) {
        for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
        controller.close()
      },
    }))
  })
  const output = await run({ scenario_id: 'a' })
  assert.deepEqual(output.latestRun, result)
  assert.equal(output.responses.a.reasoning, '☃')
  assert.deepEqual(JSON.parse(output.responses.a.output), result.outcome.action)
})

test('batch progress survives interruption, but only a saved leaderboard counts as complete', async t => {
  const progress =
    'event: status\ndata: {"state":"started","batch_id":"x","task_count":2}\n\n' +
    'event: scenario_result\ndata: {"scenario_id":"a","action":{},"score":{"label":"ok"}}\n\n' +
    'event: scenario_error\ndata: {"scenario_id":"b","message":"Bad response"}\n\n'
  let saved = false
  t.mock.method(globalThis, 'fetch', async () => new Response(new ReadableStream({
    start(controller) {
      const final = saved ? 'event: batch_result\ndata: {"batch_id":"x","leaderboard":{"rows":[]}}\n\n' : ''
      controller.enqueue(new TextEncoder().encode(progress + final))
    },
    pull(controller) {
      if (saved) controller.error(new Error('Lost the trailing status'))
      else controller.close()
    },
  })))
  const partial = await run({})
  assert.match(partial.error, /without a result/)
  assert.equal(partial.responses.a.scoreLabel, 'ok')
  assert.equal(partial.responses.b.output, 'Bad response')
  assert.equal(partial.leaderboard, undefined)
  saved = true
  const complete = await run({})
  assert.equal(complete.runState, 'complete')
  assert.deepEqual(complete.leaderboard, { rows: [] })
  assert.deepEqual(complete.responses, partial.responses)
})

test('batch rejection surfaces the validation reason and never retries a launch', async t => {
  const request = t.mock.method(globalThis, 'fetch', async () => new Response('event: error\ndata: {"message":"Selection quarantined"}\n\n'))
  assert.equal((await run({})).error, 'Selection quarantined')
  assert.equal(request.mock.callCount(), 1)
})
