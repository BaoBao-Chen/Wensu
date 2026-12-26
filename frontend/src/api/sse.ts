/**
 * SSE 客户端：fetch + ReadableStream（契约 §0 / §3.2 / §2.6）。
 * 原生 EventSource 只支持 GET，无法携带问答 body，因此自行解析事件流：
 * - 先归一化 CRLF（后端帧分隔可能是 \r\n\r\n，直接按 \n\n 切不到）
 * - 按空行 `\n\n` 切帧，兼容半帧 / 粘包（剩余字节留在 buffer，等下一块拼齐）
 * - 解析 `event:` / `data:`，data 优先按 JSON 解析，失败则按纯文本
 * - 支持 AbortController 中断（切换会话 / 新建问答时终止上一条流）
 *
 * 切帧与解析逻辑抽到纯函数（normalizeCrLf / parseFrame / extractFrames），
 * 便于单测覆盖 CRLF 归一化、粘包与半帧场景，不依赖真实 fetch。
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

/** 归一化换行：\r\n / \r 统一为 \n，保证后续按 \n\n 切帧 */
export function normalizeCrLf(input: string): string {
  return input.replace(/\r\n?/g, '\n')
}

/** 解析单帧文本；空帧返回 null */
export function parseFrame(raw: string): SseFrame | null {
  if (!raw.trim()) return null
  let event = 'message'
  const dataLines: string[] = []
  for (const line of normalizeCrLf(raw).split('\n')) {
    if (line.startsWith('event:')) {
      event = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).replace(/^ /, ''))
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
 * 从缓冲文本中切出完整帧；未凑齐的半帧留在 rest 里等下一块拼齐。
 * 返回已解析帧与剩余缓冲文本。
 */
export function extractFrames(buffer: string): { frames: SseFrame[]; rest: string } {
  const normalized = normalizeCrLf(buffer)
  const frames: SseFrame[] = []
  let rest = normalized
  let sep: number
  while ((sep = rest.indexOf('\n\n')) >= 0) {
    const raw = rest.slice(0, sep)
    rest = rest.slice(sep + 2)
    const frame = parseFrame(raw)
    if (frame) frames.push(frame)
  }
  return { frames, rest }
}

interface OpenStreamOptions {
  method: 'GET' | 'POST'
  url: string
  body?: unknown
  handlers: StreamHandlers
}

/** 打开一条 SSE 流；返回的 abort 可中断读取。 */
function openStream({ method, url, body, handlers }: OpenStreamOptions): { abort: () => void } {
  const controller = new AbortController()
  const external = handlers.signal
  external?.addEventListener('abort', () => controller.abort())

  void (async () => {
    let res: Response
    try {
      res = await fetch(url, {
        method,
        headers:
          method === 'POST'
            ? { 'Content-Type': 'application/json; charset=utf-8' }
            : {},
        body: body === undefined ? undefined : JSON.stringify(body),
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
        const { frames, rest } = extractFrames(buffer)
        buffer = rest
        for (const frame of frames) handlers.onEvent(frame)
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

/** POST 流式问答（契约 §3.2） */
export function postStream(
  url: string,
  body: unknown,
  handlers: StreamHandlers,
): { abort: () => void } {
  return openStream({ method: 'POST', url, body, handlers })
}

/** GET SSE 流（文档解析任务 jobs/{job_id}/stream，契约 §2.6） */
export function getStream(url: string, handlers: StreamHandlers): { abort: () => void } {
  return openStream({ method: 'GET', url, handlers })
}
