import test from 'node:test'
import assert from 'node:assert/strict'
import { readSSE } from '../src/utils/sse.js'

test('reassembles UTF-8, CRLF delimiters, and multi-line data across byte boundaries', async () => {
  const encoder = new TextEncoder()
  const bytes = encoder.encode(': heartbeat\r\n\r\ndata: {"type":"token",\r\ndata: "content":"去雨"}\r\n\r\ndata: {"type":"done"}\n\n')
  const stream = new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  })
  const events = []
  await readSSE(stream, (event) => events.push(event))
  assert.deepEqual(events, [{ type: 'token', content: '去雨' }, { type: 'done' }])
})

test('reports a stream ending without a terminal event', async () => {
  const stream = new ReadableStream({ start(controller) { controller.close() } })
  await assert.rejects(() => readSSE(stream, () => {}), /连接意外结束/)
})

test('stops when server emits an error', async () => {
  const encoder = new TextEncoder()
  let cancelled = false
  const stream = new ReadableStream({
    start(controller) { controller.enqueue(encoder.encode('data: {"type":"error","code":"RUN_TIMEOUT"}\n\n')) },
    cancel() { cancelled = true },
  })
  const seen = []
  await readSSE(stream, (event) => seen.push(event.code))
  assert.deepEqual(seen, ['RUN_TIMEOUT'])
  assert.equal(cancelled, true)
})
