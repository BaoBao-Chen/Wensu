import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryOptions,
} from '@tanstack/react-query'
import { API_BASE, API_MODE, request, requestBlob, requestFormData } from './http'
import { getStream, postStream, type StreamHandlers } from './sse'
import { startMockStream } from './mock'
import { normalizeChapterTree, type RawChapter } from '@/lib/chapters'
import { fetchOcrCloud, fetchOcrStatus, triggerOcr } from './ocr'
import type {
  ChapterNode,
  ComparisonResult,
  CompareDetailResult,
  CompareSummary,
  ConversationDetail,
  ConversationSummary,
  DeleteDocumentResult,
  DocumentSummary,
  ExportPayload,
  FeasibilityMatrixResult,
  FeasibilityResult,
  HealthInfo,
  JobHandle,
  OcrCloudStatus,
  OcrStatusMap,
  OcrTriggerResult,
  PageEnvelope,
  QuickSearchResult,
  StatsOverview,
} from './types'
import { triggerDownload } from '@/lib/download'

/** mock 模式占位：统计缺省为空态，不编造文档数 / 片段数 */
const EMPTY_STATS: StatsOverview = {
  documents: 0,
  chapters: 0,
  chunks: 0,
  unsupported_claims: 0,
  citation_coverage: null,
  recent_documents: [],
}

/** 健康检查 */
export function useHealth() {
  return useQuery<HealthInfo>({
    queryKey: ['health'],
    queryFn: async () => {
      if (API_MODE === 'mock') {
        return {
          model: '—',
          dimension: 0,
          chunk_strategy: '—',
          rerank_enabled: false,
          rerank_threshold: null,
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
      if (API_MODE === 'mock') return EMPTY_STATS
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
  /** 排序方向（后端白名单：uploaded_at，asc/desc） */
  order?: 'asc' | 'desc'
}

/**
 * 文档库列表（筛选 / 搜索 / 排序 / 分页由后端处理，契约 §2.2）。
 * 返回完整分页信封：``total`` 用于「共 N 篇」与末页判断。
 */
export function useDocuments(
  params: DocumentQuery = {},
  options?: Partial<UseQueryOptions<PageEnvelope<DocumentSummary>>>,
) {
  const { query, fileType, status, page, pageSize, order } = params
  return useQuery<PageEnvelope<DocumentSummary>>({
    queryKey: ['documents', query, fileType, status, page, pageSize, order],
    ...options,
    queryFn: async () => {
      const empty: PageEnvelope<DocumentSummary> = {
        items: [],
        total: 0,
        page: page ?? 1,
        page_size: pageSize ?? 10,
      }
      if (API_MODE === 'mock') return empty
      const res = await request<PageEnvelope<DocumentSummary>>('/documents', {
        query: { query, file_type: fileType, status, page, page_size: pageSize, order },
      })
      return {
        items: res.items ?? [],
        total: res.total ?? (res.items?.length ?? 0),
        page: res.page ?? page ?? 1,
        page_size: res.page_size ?? pageSize ?? 10,
      }
    },
  })
}

/** 文档章节树（契约 §2.4：parent_id / children 层级） */
export function useChapters(docId: string | null) {
  return useQuery<ChapterNode[]>({
    queryKey: ['chapters', docId],
    enabled: !!docId,
    queryFn: async () => {
      if (API_MODE === 'mock') return []
      const res = await request<{ items: RawChapter[] }>(`/documents/${docId}/chapters`)
      return normalizeChapterTree(res.items)
    },
  })
}

export interface ConversationQuery {
  query?: string
  page?: number
  pageSize?: number
  pinned?: boolean
}

/** 问答历史会话列表（契约 §6.1）；返回 items 与后端真实 total，避免分页截断后角标恒为 20 */
export interface ConversationListResult {
  items: ConversationSummary[]
  total: number
}

export function useConversations(params: ConversationQuery = {}) {
  const { query, page = 1, pageSize = 100, pinned } = params
  return useQuery<ConversationListResult>({
    queryKey: ['conversations', query, page, pageSize, pinned],
    queryFn: async () => {
      if (API_MODE === 'mock') return { items: [], total: 0 }
      const res = await request<PageEnvelope<ConversationSummary>>('/conversations', {
        query: { query, page, page_size: pageSize, pinned },
      })
      const items = res.items.map((c) => ({
        conversation_id: c.conversation_id ?? (c as { id?: string }).id,
        title: c.title,
        first_question: c.first_question || c.title,
        message_count: c.message_count ?? null,
        pinned: c.pinned,
        updated_at: c.updated_at,
        doc_names: c.doc_names ?? [],
        badges: c.badges ?? [],
      }))
      const total = typeof res.total === 'number' ? res.total : items.length
      return { items, total }
    },
  })
}

/** 会话详情（Y-01 历史回读）：GET /api/conversations/{id} */
export function useConversationDetail(id: string | null | undefined) {
  return useQuery<ConversationDetail>({
    queryKey: ['conversations', 'detail', id],
    enabled: !!id,
    queryFn: async () => {
      if (API_MODE === 'mock') throw new Error('未连接后端：会话详情不可用')
      const res = await request<ConversationDetail>(`/conversations/${id}`)
      return { ...res, messages: res.messages ?? [] }
    },
  })
}

/** 单条对比记录详情（P-08 历史回读）：GET /api/compare/{id} */
export function useCompareById(id: string | null | undefined) {
  return useQuery<ComparisonResult & { id?: string; created_at?: string }>({
    queryKey: ['compare', 'detail', id],
    enabled: !!id,
    queryFn: async () => {
      if (API_MODE === 'mock') throw new Error('未连接后端：对比记录不可用')
      return request<ComparisonResult & { id?: string; created_at?: string }>(`/compare/${id}`)
    },
  })
}

/** ⌘K 快速搜索（G-02）：GET /api/search/quick */
export function useQuickSearch(query: string, enabled = true) {
  return useQuery<QuickSearchResult>({
    queryKey: ['search', 'quick', query],
    enabled,
    staleTime: 5_000,
    queryFn: async () => {
      if (API_MODE === 'mock') return { items: [], total: 0 }
      return request<QuickSearchResult>('/search/quick', { query: { q: query, limit: 12 } })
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
      if (API_MODE === 'mock') throw new Error('未连接后端：对比接口未启用')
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
      if (API_MODE === 'mock') throw new Error('未连接后端：对比详情接口未启用')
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
      if (API_MODE === 'mock') throw new Error('未连接后端：可比性预检未启用')
      return request<FeasibilityResult>('/compare/feasibility', {
        method: 'POST',
        body: { left_doc_id: input!.leftDocId, right_doc_id: input!.rightDocId },
      })
    },
  })
}

/**
 * 整矩阵快照（GET /api/compare/feasibility/matrix）。
 * 进页面拉一次全量有序对；切首篇只在本地索引派生候选，不再发逐篇请求。
 * ``matrix_version`` 由后端随数据返回；数据版本变化时 react-query 按 key 重拉。
 */
export function useFeasibilityMatrix() {
  return useQuery<FeasibilityMatrixResult>({
    queryKey: ['compare', 'feasibility', 'matrix'],
    queryFn: async () => {
      if (API_MODE === 'mock') throw new Error('未连接后端：可比性矩阵未启用')
      return request<FeasibilityMatrixResult>('/compare/feasibility/matrix', { method: 'GET' })
    },
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  })
}

/** 统一导出：问答 / 对比 / 章节 / 文档打包为 md / json / pdf 文件流并落盘 */
export async function exportRecord(payload: ExportPayload): Promise<void> {
  const { blob, filename } = await requestBlob('/export', {
    method: 'POST',
    body: payload,
  })
  triggerDownload(blob, filename)
}

/** 流式问答入口：mock 走空占位桩，real 走 POST /api/chat/stream（契约 §3.2） */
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

/** 把后端任务句柄响应归一化为前端 JobHandle（兼容 tasks 数组 / 单对象两种形态） */
function normalizeJobHandles(json: unknown): JobHandle[] {
  const obj = (json ?? {}) as Record<string, unknown>
  const tasks = Array.isArray(obj.tasks) ? obj.tasks : Array.isArray(obj.jobs) ? obj.jobs : null
  if (Array.isArray(tasks)) {
    return tasks.map((t) => {
      const x = (t ?? {}) as Record<string, unknown>
      return {
        job_id: String(x.job_id ?? x.task_id ?? ''),
        doc_id: (x.doc_id as string) ?? null,
        status: String(x.status ?? 'pending'),
        filename: (x.filename as string) ?? null,
        error: (x.error as string) ?? null,
      }
    })
  }
  return [
    {
      job_id: String(obj.job_id ?? ''),
      doc_id: (obj.doc_id as string) ?? null,
      status: String(obj.status ?? 'pending'),
      filename: (obj.filename as string) ?? null,
      error: (obj.error as string) ?? null,
    },
  ]
}

/**
 * 异步上传文档（multipart，契约 §2.6）。
 * 返回后端分配的任务句柄；进度由 streamDocumentJob 挂 SSE 流读取。
 */
export async function uploadDocuments(
  files: File[],
  collection?: string,
): Promise<JobHandle[]> {
  const form = new FormData()
  for (const file of files) form.append('files', file)
  if (collection) form.append('collection', collection)
  const json = await requestFormData<unknown>('/documents/upload-async', form)
  return normalizeJobHandles(json)
}

/** 挂接文档解析任务 SSE 流（GET /api/documents/jobs/{job_id}/stream） */
export function streamDocumentJob(
  jobId: string,
  handlers: StreamHandlers,
): { abort: () => void } {
  if (API_MODE === 'mock') return startMockStream(handlers)
  return getStream(`${API_BASE}/documents/jobs/${jobId}/stream`, handlers)
}

/** 重新解析指定文档（POST /api/documents/{doc_id}/reparse） */
export function useReparseDocument() {
  const queryClient = useQueryClient()
  return useMutation<JobHandle, Error, { docId: string }>({
    mutationFn: async ({ docId }) =>
      request<JobHandle>(`/documents/${docId}/reparse`, { method: 'POST' }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['documents'] }),
  })
}

/** 删除文档（DELETE /api/documents/{doc_id}）；成功后刷新列表 */
export function useDeleteDocument() {
  const queryClient = useQueryClient()
  return useMutation<DeleteDocumentResult, Error, { docId: string }>({
    mutationFn: async ({ docId }) =>
      request<DeleteDocumentResult>(`/documents/${docId}`, { method: 'DELETE' }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['documents'] }),
  })
}

/** 文档 OCR 状态映射（status + 离线缓存命中标记） */
export function useOcrStatus() {
  return useQuery<OcrStatusMap>({
    queryKey: ['documents', 'ocr-status'],
    queryFn: fetchOcrStatus,
  })
}

/** 云端 OCR 可达性探测（按钮置灰 + 中文原因侧注） */
export function useOcrCloud() {
  return useQuery<OcrCloudStatus>({
    queryKey: ['ocr', 'cloud-status'],
    staleTime: 10_000,
    queryFn: fetchOcrCloud,
  })
}

/** 显式触发 OCR；成功后刷新文档列表与 OCR 状态映射 */
export function useTriggerOcr() {
  const queryClient = useQueryClient()
  return useMutation<OcrTriggerResult, Error, { docId: string }>({
    mutationFn: async ({ docId }) => triggerOcr(docId),
    onSuccess: () =>
      void queryClient.invalidateQueries({ queryKey: ['documents', 'ocr-status'] }),
  })
}

export type { SseFrame } from './sse'
