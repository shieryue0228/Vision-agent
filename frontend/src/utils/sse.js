export async function readSSE(stream, onEvent) {
  const reader = stream.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let completed = false
  try {
    while (!completed) {
      const { done, value } = await reader.read()
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true })
      let boundary = /\r?\n\r?\n/.exec(buffer)
      while (boundary && !completed) {
        const frame = buffer.slice(0, boundary.index)
        buffer = buffer.slice(boundary.index + boundary[0].length)
        const lines = frame.split(/\r?\n/).filter((line) => line.startsWith('data:'))
        if (lines.length) {
          const event = JSON.parse(lines.map((line) => line.slice(5).replace(/^ /, '')).join('\n'))
          onEvent(event)
          completed = ['done', 'error', 'interrupt'].includes(event.type)
        }
        boundary = /\r?\n\r?\n/.exec(buffer)
      }
      if (done && !completed) throw new Error('连接意外结束，请重新打开会话查看执行记录')
    }
  } finally {
    try {
      await reader.cancel()
    } catch {
      // A request aborted by the caller can already have closed the stream.
    }
    reader.releaseLock()
  }
}
