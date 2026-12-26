/**
 * 问答历史域接口（Y-01 ~ Y-09）
 *
 * 列表 / 改名 / 置顶 / 删除 / 批量操作走 REST；单条导出 md 与会话打包 zip 走二进制流下载。
 * 会话打包接口（POST /api/export/conversations）由 EXP 域提供；若其尚未就绪，
 * 本文件按契约路径直调，失败时 toast 报错，不编造下载结果。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { request, requestBlob } from './http'
import { triggerDownload } from '@/lib/download'
import type {
  BatchConversationsResult,
  ConversationExportRequest,
  ConversationSummary,
  PageEnvelope,
} from './types'

export interface HistoryListParams {
  /** 标题 / 消息正文关键词 */
  query?: string
  /** updated_at 下界（UTC ISO8601） */
  from?: string
  /** updated_at 上界（UTC ISO8601） */
  to?: string
  /** 仅保留引用过该文档的会话 */
  docId?: string
  page?: number
  pageSize?: number
}

function normalizeSummary(raw: Record<string, unknown>): ConversationSummary {
  const id = String(raw.conversation_id ?? raw.id ?? '')
  const title = String(raw.title ?? '')
  const firstQuestion = String(raw.first_question ?? title) || '未命名会话'
  return {
    conversation_id: id,
    title,
    first_question: firstQuestion,
    message_count:
      typeof raw.message_count === 'number' ? raw.message_count : null,
    citation_count:
      typeof raw.citation_count === 'number' ? raw.citation_count : null,
    pinned: Boolean(raw.pinned),
    updated_at: String(raw.updated_at ?? ''),
    doc_names: Array.isArray(raw.doc_names) ? raw.doc_names.map(String) : [],
    badges: Array.isArray(raw.badges) ? raw.badges.map(String) : [],
  }
}

/** 会话列表（关键词 / 时间区间 / 文档筛选叠加，后端过滤、后端排序） */
export function useHistoryConversations(params: HistoryListParams) {
  const { query, from, to, docId, page, pageSize } = params
  return useQuery<PageEnvelope<ConversationSummary>>({
    queryKey: ['conversations', 'history', query, from, to, docId, page, pageSize],
  queryFn: async () => {
      const res = await request<PageEnvelope<Record<string, unknown>>>('/conversations', {
        query: { query, from, to, doc_id: docId, page, page_size: pageSize },
      })
      const items = (res.items ?? []).map(normalizeSummary)
      return {
        items,
        total: res.total ?? items.length,
        page: res.page ?? 1,
        page_size: res.page_size ?? pageSize ?? 20,
      }
    },
  })
}

function useHistoryInvalidator() {
  const client = useQueryClient()
  return () => void client.invalidateQueries({ queryKey: ['conversations'] })
}

/** 重命名会话（Y-07）：PATCH /api/conversations/{id} { title } */
export function useRenameConversation() {
  const invalidate = useHistoryInvalidator()
  return useMutation<ConversationSummary, Error, { id: string; title: string }>({
    mutationFn: async ({ id, title }) =>
      request<ConversationSummary>(`/conversations/${id}`, {
        method: 'PATCH',
        body: { title },
      }),
    onSuccess: invalidate,
  })
}

/** 置顶 / 取消置顶（Y-07）：PATCH /api/conversations/{id} { pinned } */
export function useSetPinned() {
  const invalidate = useHistoryInvalidator()
  return useMutation<ConversationSummary, Error, { id: string; pinned: boolean }>({
    mutationFn: async ({ id, pinned }) =>
      request<ConversationSummary>(`/conversations/${id}`, {
        method: 'PATCH',
        body: { pinned },
      }),
    onSuccess: invalidate,
  })
}

/** 删除单条会话（Y-07）：DELETE /api/conversations/{id}，两步武装由调用方保证 */
export function useDeleteConversation() {
  const invalidate = useHistoryInvalidator()
  return useMutation<unknown, Error, { id: string }>({
    mutationFn: async ({ id }) =>
      request<unknown>(`/conversations/${id}`, { method: 'DELETE' }),
    onSuccess: invalidate,
  })
}

/** 批量操作（Y-06）：POST /api/conversations/batch { action, ids } */
export function useBatchConversations() {
  const invalidate = useHistoryInvalidator()
  return useMutation<
    BatchConversationsResult,
    Error,
    { action: 'delete' | 'pin' | 'unpin'; ids: string[] }
  >({
    mutationFn: async ({ action, ids }) =>
      request<BatchConversationsResult>('/conversations/batch', {
        method: 'POST',
        body: { action, ids },
      }),
    onSuccess: invalidate,
  })
}

/** 单条会话导出 md（Y-07）：GET /api/conversations/{id}/export?format=md，真下载 */
export async function downloadConversationMarkdown(id: string): Promise<void> {
  const { blob, filename } = await requestBlob(`/conversations/${id}/export`, {
    method: 'GET',
    query: { format: 'md' },
  })
  triggerDownload(blob, filename)
}

/**
 * 会话打包导出 zip（Y-06 / Y-09）：POST /api/export/conversations。
 * 走 EXP 域契约路径；返回 zip 流并落盘。
 */
export async function downloadConversationsZip(payload: ConversationExportRequest): Promise<void> {
  const { blob, filename } = await requestBlob('/export/conversations', {
    method: 'POST',
    body: payload,
  })
  triggerDownload(blob, filename)
}
