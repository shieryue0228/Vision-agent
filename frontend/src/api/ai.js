import { baseURL } from './client.js'
import { session, signOut } from '../stores/session.js'
import { readSSE } from '../utils/sse.js'

export function chatStream(body, signal, onEvent) {
  return stream('/api/ai/chat/stream', body, signal, onEvent)
}

export function resumeStream(id, body, signal, onEvent) {
  return stream(`/api/ai/runs/${id}/resume`, body, signal, onEvent)
}

async function stream(path, body, signal, onEvent) {
  const response = await fetch(`${baseURL}${path}`, {
    method: 'POST', signal,
    headers: {
      'Content-Type': 'application/json', Accept: 'text/event-stream',
      Authorization: `Bearer ${session.token}`,
    },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    const error = await response.json().catch(() => ({}))
    if (response.status === 401) signOut()
    throw new Error(error.message || '无法开启会话')
  }
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('服务未返回有效的数据流')
  }
  await readSSE(response.body, onEvent)
}
