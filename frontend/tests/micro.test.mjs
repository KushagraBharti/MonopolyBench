import assert from 'node:assert/strict'
import { test } from 'node:test'
import { fetchMicroCatalog, runMicroBatchStream, runMicroScenarioStream } from '../src/net/micro.ts'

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

test('a fragmented stream preserves Unicode, event order and a final result without a trailing blank line', async t => {
  const bytes = new TextEncoder().encode(
    ': keep-alive\r\n\r\nevent: status\r\ndata: {"state":"started"}\r\n\r\n' +
    'event: llm_delta\ndata: {"type":"content_delta",\ndata: "text":"☃"}\n\n' +
    'event: result\ndata: {"run_id":"one"}'
  )
  t.mock.method(globalThis, 'fetch', async () => new Response(new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  })))
  const received = []
  const result = await runMicroScenarioStream({ scenario_id: 'example' }, {
    onStatus: status => received.push(status.state),
    onDelta: event => received.push(event.text),
  }, api)
  assert.equal(result.run_id, 'one')
  assert.deepEqual(received, ['started', '☃'])
})

test('a disconnect after the final result keeps the saved run or batch', async t => {
  t.mock.method(globalThis, 'fetch', async url => {
    const event = url.includes('batches') ? 'batch_result' : 'result'
    const record = event === 'batch_result' ? { batch_id: 'batch' } : { run_id: 'one' }
    let delivered = false
    return new Response(new ReadableStream({
      pull(controller) {
        if (delivered) return controller.error(new Error('Lost the trailing status'))
        delivered = true
        controller.enqueue(new TextEncoder().encode('event: ' + event + '\ndata: ' + JSON.stringify(record) + '\n\n'))
      },
    }))
  })
  assert.equal((await runMicroScenarioStream({ scenario_id: 'example' }, {}, api)).run_id, 'one')
  assert.equal((await runMicroBatchStream({}, {}, api)).batch_id, 'batch')
})

test('batch rejection surfaces the validation reason and never retries a launch', async t => {
  const request = t.mock.method(globalThis, 'fetch', async () => new Response('event: error\ndata: {"message":"Selection quarantined"}\n\n'))
  await assert.rejects(runMicroBatchStream({}, {}, api), /Selection quarantined/)
  assert.equal(request.mock.callCount(), 1)
})

test('a partial batch reports each scenario accurately but never claims overall completion', async t => {
  t.mock.method(globalThis, 'fetch', async () => new Response(
    'event: scenario_result\ndata: {"scenario_id":"a","run_id":"one"}\n\n' +
    'event: scenario_error\ndata: {"scenario_id":"b","message":"Bad response"}\n\n'
  ))
  const results = []
  await assert.rejects(runMicroBatchStream({}, {
    onScenarioResult: item => results.push([item.scenario_id, item.run_id]),
    onScenarioError: item => results.push([item.scenario_id, item.message]),
  }, api), /without a result/)
  assert.deepEqual(results, [['a', 'one'], ['b', 'Bad response']])
})
