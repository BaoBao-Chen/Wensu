/**
 * SSE 客户端：POST + fetch + ReadableStream（契约 §0 / §3.2）。
 * 原生 EventSource 只支持 GET，无法携带问答 body，因此这里自行解析事件流：
 * - 按空行 `\n\n` 切帧，兼容半帧 / 粘包（剩余字节留在 buffer，等下一块拼齐）
 * - 解析 `event:` / `data:`，data 优先按 JSON 解析，失败则按纯文本
 * - 支持 AbortController 中断（切换会话 / 新建问答时终止上一条流）
 */

export interface SseFrame {
  event: string
  data: unknown
}

export interface StreamHandlers {
  onEvent: (frame: SseFrame) => void
  onError?: (err: Error) => void
  signal?: AbortSignal
}

function parseFrame(raw: string): SseFrame | null {
  if (!raw.trim()) return null
  let event = 'message'
  const dataLines: string[] = []
  for (const line of raw.split('\n')) {
    if (line.startsWith('event:')) {
      event = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).replace(/^ /, '').replace(/\r$/, ''))
    }
  }
  const rawData = dataLines.join('\n')
  let data: unknown = rawData
  try {
    data = JSON.parse(rawData)
  } catch {
    // 纯文本增量，保持字符串
  }
  return { event, data }
}

/**
 * 发起 POST 流式请求；返回的 abort 可中断读取。
 * 调用方应在组件卸载 / 切换会话时调用 abort()。
 */
export function postStream(
  url: string,
  body: unknown,
  handlers: StreamHandlers,
): { abort: () => void } {
  const controller = new AbortController()
  const external = handlers.signal
  external?.addEventListener('abort', () => controller.abort())

  void (async () => {
    let res: Response
    try {
      res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json; charset=utf-8' },
        body: JSON.stringify(body),
        signal: controller.signal,
      })
    } catch (err) {
      if (controller.signal.aborted) return
      handlers.onError?.(err instanceof Error ? err : new Error('SSE 连接失败'))
      return
    }

    if (!res.ok || !res.body) {
      handlers.onError?.(new Error(`SSE 响应异常（${res.status}）`))
      return
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    try {
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        // 归一化 CRLF：后端帧分隔为 \r\n\r\n，直接按 \n\n 切不到
        buffer = buffer.replace(/\r\n/g, '\n')

        let sep: number
        // 按 \n\n 切帧；未凑齐的半帧留在 buffer 里
        while ((sep = buffer.indexOf('\n\n')) >= 0) {
          const raw = buffer.slice(0, sep)
          buffer = buffer.slice(sep + 2)
          const frame = parseFrame(raw)
          if (frame) handlers.onEvent(frame)
        }
      }
      // 收尾：flush 残留帧
      const tail = buffer.trim()
      if (tail) {
        const frame = parseFrame(tail)
        if (frame) handlers.onEvent(frame)
      }
    } catch (err) {
      if (controller.signal.aborted) return
      handlers.onError?.(err instanceof Error ? err : new Error('SSE 读取中断'))
    }
  })()

  return {
    abort: () => controller.abort(),
  }
}
