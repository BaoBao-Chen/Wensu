/**
 * 章节 / 全文摘要接口封装（L-02 全文总结 / L-03 本章摘要）。
 *
 * 流式：POST ``/documents/{doc_id}/summaries/stream``，SSE 事件六类
 * ``started / cache_hit / chapter_started / chapter_done / done / error``；
 * 另留非流式兜底 ``createSummary`` 与缓存列表 ``listSummaries``。
 */
import { API_BASE, API_MODE, request } from './http'
import { postStream, type StreamHandlers } from './sse'

export interface SummaryCitation {
  index: number
  chunk_id: string
  doc_id: string
  doc_name: string
  section_title: string
  section_path: string
  page_start: number | null
  page_end: number | null
  text_snippet: string
}

export interface SummaryKeyPoint {
  content: string
  citations: SummaryCitation[]
}

export interface SummaryOut {
  doc_id: string
  scope: 'chapter' | 'document'
  section_id: string | null
  title: string
  summary: string
  key_points: SummaryKeyPoint[]
  citations: SummaryCitation[]
  model: string
  prompt_version: string
  cached: boolean
  created_at: string
}

/** 章节进度帧（chapter_started / chapter_done 共用） */
export interface ChapterProgress {
  index: number
  total: number
  section_id?: string
  title?: string
  elapsed_ms?: number
  key_points?: number
}

export interface SummaryStreamHandlers {
  onStarted?: (info: { doc_id: string; scope: string; collection: string }) => void
  onCacheHit?: (info: { doc_id: string; scope: string }) => void
  onChapterStarted?: (chapter: ChapterProgress) => void
  onChapterDone?: (chapter: ChapterProgress) => void
  onDone: (summary: SummaryOut) => void
  onError: (err: Error) => void
}

interface SummaryStreamBody {
  scope: 'chapter' | 'document'
  section_id?: string | null
  force_refresh?: boolean
}

/** 解析 SSE 帧并按事件名分发；返回 abort 可中断读取。 */
export function streamSummary(
  docId: string,
  body: SummaryStreamBody,
  handlers: SummaryStreamHandlers,
): { abort: () => void } {
  if (API_MODE === 'mock') {
    handlers.onError(new Error('未连接后端：摘要不可用（mock）'))
    return { abort: () => undefined }
  }
  const streamHandlers: StreamHandlers = {
    onEvent: (frame) => {
      const data = (frame.data ?? {}) as Record<string, unknown>
      switch (frame.event) {
        case 'started':
          handlers.onStarted?.(data as never)
          break
        case 'cache_hit':
          handlers.onCacheHit?.(data as never)
          break
        case 'chapter_started':
          handlers.onChapterStarted?.(data as unknown as ChapterProgress)
          break
        case 'chapter_done':
          handlers.onChapterDone?.(data as unknown as ChapterProgress)
          break
        case 'done':
          handlers.onDone(data as unknown as SummaryOut)
          break
        case 'error': {
          const code = Number(data.code ?? 0)
          const message = String(data.message ?? '摘要生成失败')
          handlers.onError(new Error(code === 404 ? `未找到对应章节：${message}` : message))
          break
        }
        default:
          break
      }
    },
    onError: (err) => handlers.onError(err),
  }
  return postStream(`${API_BASE}/documents/${docId}/summaries/stream`, body, streamHandlers)
}

/** 非流式兜底：直接生成（或命中缓存）摘要 */
export async function createSummary(
  docId: string,
  body: SummaryStreamBody,
): Promise<SummaryOut> {
  return request<SummaryOut>(`/documents/${docId}/summaries`, {
    method: 'POST',
    body,
  })
}

/** 读取已缓存摘要列表（scope=chapter / document） */
export async function listSummaries(
  docId: string,
  scope?: 'chapter' | 'document',
): Promise<SummaryOut[]> {
  return request<SummaryOut[]>(`/documents/${docId}/summaries`, {
    query: scope ? { scope } : undefined,
  })
}
