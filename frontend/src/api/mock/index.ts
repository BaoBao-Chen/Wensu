import type { SseFrame } from '../sse'
import { DEMO_ANSWER_MARKDOWN } from './answer'
import {
  MOCK_CHAPTERS,
  MOCK_CITATIONS,
  MOCK_CONVERSATIONS,
  MOCK_DOCUMENTS,
  MOCK_STATS,
  MOCK_STEPS,
  MOCK_STEPS_STAGE1,
  MOCK_STEPS_STAGE2,
} from './data'

export {
  MOCK_STATS,
  MOCK_DOCUMENTS,
  MOCK_CHAPTERS,
  MOCK_CITATIONS,
  MOCK_STEPS,
  MOCK_STEPS_STAGE1,
  MOCK_STEPS_STAGE2,
  MOCK_CONVERSATIONS,
}

export const delay = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

export interface MockStreamHandlers {
  onEvent: (frame: SseFrame) => void
  onError?: (err: Error) => void
  signal?: AbortSignal
}

/**
 * 按契约 §3.2 的固定事件序列模拟一条流式问答（两段式 steps）：
 * conversation → citations → steps(1 检索段) → retrieval → delta×N
 * → verification → steps(2 回填) → done
 * 数值（步数 / 耗时 / 引用分 / 判定）与设计图一致。
 */
export function startMockStream(handlers: MockStreamHandlers): { abort: () => void } {
  let cancelled = false
  const timers: ReturnType<typeof setTimeout>[] = []

  const later = (ms: number, fn: () => void) => {
    const t = setTimeout(() => {
      if (!cancelled) fn()
    }, ms)
    timers.push(t)
  }

  handlers.signal?.addEventListener('abort', () => {
    cancelled = true
    timers.forEach(clearTimeout)
  })

  later(60, () => handlers.onEvent({ event: 'conversation', data: { conversation_id: 'conv_01' } }))
  later(150, () => handlers.onEvent({ event: 'citations', data: MOCK_CITATIONS }))
  later(260, () => handlers.onEvent({ event: 'steps', data: MOCK_STEPS_STAGE1 }))
  later(350, () =>
    handlers.onEvent({ event: 'retrieval', data: { recalled: 24, reranked: 4, threshold: 0.82 } }),
  )

  // 打字机：按小片段逐帧推送 delta，模拟流式增量（[\s\S] 需保留换行，否则 Markdown 结构丢失）
  const pieces = DEMO_ANSWER_MARKDOWN.match(/[\s\S]{1,12}/g) ?? []
  let t = 440
  for (const piece of pieces) {
    later(t, () => handlers.onEvent({ event: 'delta', data: piece }))
    t += 26
  }

  later(t + 40, () =>
    handlers.onEvent({
      event: 'verification',
      data: { passed: true, unsupported_claims: [], refused_by: null },
    }),
  )
  // 第二段回填帧：生成结束后补发，同 id 覆盖后三步耗时
  later(t + 80, () => handlers.onEvent({ event: 'steps', data: MOCK_STEPS_STAGE2 }))
  later(t + 120, () => handlers.onEvent({ event: 'done', data: { status: 'ok' } }))

  return {
    abort: () => {
      cancelled = true
      timers.forEach(clearTimeout)
    },
  }
}
