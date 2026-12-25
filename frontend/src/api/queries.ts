import { useQuery, useMutation, type UseQueryOptions } from '@tanstack/react-query'
import { API_BASE, API_MODE, request, requestBlob } from './http'
import { postStream, type SseFrame, type StreamHandlers } from './sse'
import { delay, startMockStream } from './mock'
import {
  MOCK_CHAPTERS,
  MOCK_CONVERSATIONS,
  MOCK_DOCUMENTS,
  MOCK_FEASIBILITY_NEGATIVE,
  MOCK_FEASIBILITY_POSITIVE,
  MOCK_RECENT,
  MOCK_STATS,
} from './mock/data'
import type {
  Chapter,
  ComparisonResult,
  CompareDetailResult,
  CompareSummary,
  ConversationSummary,
  DocumentSummary,
  ExportPayload,
  FeasibilityResult,
  HealthInfo,
  PageEnvelope,
  StatsOverview,
} from './types'

/** 健康检查（mock 给一份演示配置，不含密钥） */
export function useHealth() {
  return useQuery<HealthInfo>({
    queryKey: ['health'],
    queryFn: async () => {
      if (API_MODE === 'mock') {
        await delay(60)
        return {
          model: 'bge-m3',
          dimension: 1024,
          chunk_strategy: 'section_tree_v2',
          rerank_enabled: true,
          rerank_threshold: 0.82,
        }
      }
      return request<HealthInfo>('/health')
    },
  })
}

/** 首页统计 + 最近解析 */
export function useStats() {
  return useQuery<StatsOverview>({
    queryKey: ['stats', 'overview'],
    queryFn: async () => {
      if (API_MODE === 'mock') {
        await delay(80)
        return { ...MOCK_STATS, recent_documents: MOCK_RECENT }
      }
      return request<StatsOverview>('/stats/overview')
    },
  })
}

export interface DocumentQuery {
  query?: string
  fileType?: string
  status?: string
  page?: number
  pageSize?: number
}

/** 文档库列表（筛选 / 搜索 / 分页由后端处理，契约 §2.2） */
export function useDocuments(params: DocumentQuery = {}, options?: Partial<UseQueryOptions<DocumentSummary[]>>) {
  const { query, fileType, status, page, pageSize } = params
  return useQuery<DocumentSummary[]>({
    queryKey: ['documents', query, fileType, status, page, pageSize],
    ...options,
    queryFn: async () => {
      if (API_MODE === 'mock') {
        await delay(100)
        return MOCK_DOCUMENTS
      }
      const res = await request<PageEnvelope<DocumentSummary>>('/documents', {
        query: { query, file_type: fileType, status, page, page_size: pageSize },
      })
      return res.items
    },
  })
}

/** 文档章节树 */
export function useChapters(docId: string | null) {
  return useQuery<Chapter[]>({
    queryKey: ['chapters', docId],
    enabled: !!docId,
    queryFn: async () => {
      if (API_MODE === 'mock') {
        await delay(80)
        return MOCK_CHAPTERS
      }
      const res = await request<{ items: Chapter[] }>(`/documents/${docId}/chapters`)
      return res.items
    },
  })
}

export interface ConversationQuery {
  query?: string
  page?: number
  pageSize?: number
  pinned?: boolean
}

/** 问答历史会话列表（契约 §6.1；后端列表项字段为 id/title/pinned/updated_at，扩展字段缺失时给空值） */
export function useConversations(params: ConversationQuery = {}) {
  const { query, page, pageSize, pinned } = params
  return useQuery<ConversationSummary[]>({
    queryKey: ['conversations', query, page, pageSize, pinned],
    queryFn: async () => {
      if (API_MODE === 'mock') {
        await delay(90)
        return MOCK_CONVERSATIONS
      }
      const res = await request<PageEnvelope<ConversationSummary>>('/conversations', {
        query: { query, page, page_size: pageSize, pinned },
      })
      return res.items.map((c) => ({
        conversation_id: c.conversation_id ?? (c as { id?: string }).id,
        title: c.title,
        first_question: c.first_question || c.title,
        message_count: c.message_count ?? null,
        pinned: c.pinned,
        updated_at: c.updated_at,
        doc_names: c.doc_names ?? [],
        badges: c.badges ?? [],
      }))
    },
  })
}

/** 最近历史对比列表（契约 §5.2） */
export function useCompareList(limit = 20) {
  return useQuery<CompareSummary[]>({
    queryKey: ['compare', 'list', limit],
    queryFn: async () => {
      if (API_MODE === 'mock') return []
      const res = await request<{ items: CompareSummary[]; count: number }>('/compare', {
        query: { limit },
      })
      return res.items
    },
  })
}

/** 发起一次跨文档对比（契约 §5.1）；手动触发，不在首屏自动拉取 */
export function useCompareMutation() {
  return useMutation<
    ComparisonResult,
    Error,
    { docIds: string[]; dimensions?: string[]; question?: string }
  >({
    mutationFn: async ({ docIds, dimensions, question }) => {
      if (API_MODE === 'mock') throw new Error('mock 模式下对比接口未启用')
      return request<ComparisonResult>('/compare', {
        method: 'POST',
        body: { doc_ids: docIds, dimensions, question },
      })
    },
  })
}

/** 对比详情：题面 + 多文档，逐文档返回证据片段 / 摘要 / 差异点（POST /api/compare/detail） */
export function useCompareDetail() {
  return useMutation<
    CompareDetailResult,
    Error,
    { docIds: string[]; question?: string }
  >({
    mutationFn: async ({ docIds, question }) => {
      if (API_MODE === 'mock') throw new Error('mock 模式下对比详情接口未启用')
      return request<CompareDetailResult>('/compare/detail', {
        method: 'POST',
        body: { doc_ids: docIds, question },
      })
    },
  })
}

/** 可比性预检入参：nonce 保证每次点击重新发起，避免命中旧缓存 */
export interface FeasibilityInput {
  leftDocId: string
  rightDocId: string
  nonce: number
}

/** mock 模式下的负样本配对（顺序无关）；其余配对走正样本 */
const MOCK_NEGATIVE_PAIR = ['doc_01', 'doc_03'].sort().join('|')

/**
 * 可比性预检（POST /api/compare/feasibility，契约 §5.3）。
 * 只有 feasible=true 才继续调详情；feasible=false 由前端展示拒绝态。
 */
export function useCompareFeasibility(
  input: FeasibilityInput | null,
  options?: { enabled?: boolean },
) {
  return useQuery<FeasibilityResult>({
    queryKey: ['compare', 'feasibility', input?.leftDocId, input?.rightDocId, input?.nonce],
    enabled: input != null && (options?.enabled ?? true),
    queryFn: async () => {
      if (API_MODE === 'mock') {
        await delay(120)
        const pair = [input!.leftDocId, input!.rightDocId].sort().join('|')
        return pair === MOCK_NEGATIVE_PAIR ? MOCK_FEASIBILITY_NEGATIVE : MOCK_FEASIBILITY_POSITIVE
      }
      return request<FeasibilityResult>('/compare/feasibility', {
        method: 'POST',
        body: { left_doc_id: input!.leftDocId, right_doc_id: input!.rightDocId },
      })
    },
  })
}

/** 浏览器触发文件下载（objectURL 一次性回收） */
function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** 统一导出：问答 / 对比结果打包为 md / json / pdf 文件流并落盘 */
export async function exportRecord(payload: ExportPayload): Promise<void> {
  const { blob, filename } = await requestBlob('/export', {
    method: 'POST',
    body: payload,
  })
  triggerDownload(blob, filename)
}

/** 流式问答入口：mock 走本地事件流，real 走 POST /api/chat/stream（契约 §3.2） */
export function startChatStream(
  body: {
    question: string
    conversation_id?: string | null
    collection?: string
    session_key?: string
  },
  handlers: StreamHandlers,
): { abort: () => void } {
  if (API_MODE === 'mock') {
    return startMockStream(handlers)
  }
  return postStream(`${API_BASE}/chat/stream`, body, handlers)
}

export type { SseFrame }
