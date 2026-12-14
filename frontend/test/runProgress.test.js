import test from 'node:test'
import assert from 'node:assert/strict'
import { readSSE } from '../src/utils/sse.js'
import { reduceRunProgress } from '../src/utils/runProgress.js'

test('interrupt is a successful terminal SSE frame and can be followed by a separate resume stream', async () => {
  const encoder = new TextEncoder()
  const seen = []
  let cancelled = false
  const stream = new ReadableStream({
    start(controller) { controller.enqueue(encoder.encode('data: {"type":"interrupt","run_id":"run","interrupt_id":"wait"}\n\n')) },
    cancel() { cancelled = true },
  })
  await readSSE(stream, (event) => seen.push(event))
  assert.deepEqual(seen, [{ type: 'interrupt', run_id: 'run', interrupt_id: 'wait' }])
  assert.equal(cancelled, true)
  const resume = new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode('data: {"type":"done","run_id":"run"}\n\n'))
      controller.close()
    },
  })
  await readSSE(resume, (event) => seen.push(event))
  assert.equal(seen[1].run_id, seen[0].run_id)
  assert.equal(seen[1].type, 'done')
})

test('same-tool tasks keep separate statuses during retry, plan update and refresh', () => {
  const plan = { tasks: [{ task_id: 'T1', tool_name: 'detect_objects' },
                         { task_id: 'T2', tool_name: 'detect_objects' }] }
  const waiting = {
    type: 'interrupt', plan, plan_version: 1, task_statuses: { T1: 'succeeded', T2: 'blocked' },
    interrupt_id: 'waiting-for-input',
  }
  let state = reduceRunProgress({}, waiting)
  assert.equal(state.waiting.interrupt_id, 'waiting-for-input')
  state = reduceRunProgress(state, { type: 'plan_updated', plan, plan_version: 2,
    task_statuses: { T1: 'succeeded', T2: 'pending' }, reason: '参数已补齐' })
  state = reduceRunProgress(state, { type: 'task_retry', task_id: 'T2' })
  assert.equal(state.waiting, null)
  assert.equal(state.version, 2)
  assert.equal(state.reason, '参数已补齐')
  assert.deepEqual(state.statuses, { T1: 'succeeded', T2: 'retrying' })
})
