/**
 * 跨文档对比域接口（P-03/P-04/P-05/P-07/P-08）。
 *
 * 与 queries.ts 中复用的可行性预检 / 整矩阵快照分开：本文件只承载对比域自有链路
 * （详情生成、历史列表、历史回读），请求口径与 http.ts 统一封装保持一致。
 */
import { useMutation, useQuery } from '@tanstack/react-query'
import { request, API_MODE } from '@/api/http'
import type {
  CompareDetailResult,
  CompareSummary,
  ComparisonResult,
} from '@/api/types'

/** POST /api/compare/detail 请求体 */
export interface CompareDetailBody {
  docIds: string[]
  question?: string
  dimensions?: string[]
  /** Q-14：true = 不复用同输入的上次结果，强制重算（差异数/对齐度会变） */
  force?: boolean
  /** 用户点击「强制查看对比详情」：跳过后端可行性闸门 */
  bypassFeasibility?: boolean
}

/** 发起一次对比详情生成（手动触发，不自动拉取） */
export function useCompareDetailApi() {
  return useMutation<CompareDetailResult, Error, CompareDetailBody>({
    mutationFn: async ({ docIds, question, dimensions, force, bypassFeasibility }) => {
      if (API_MODE === 'mock') throw new Error('未连接后端：对比详情接口未启用')
      return request<CompareDetailResult>('/compare/detail', {
        method: 'POST',
        body: {
          doc_ids: docIds,
          question,
          dimensions,
          force,
          bypass_feasibility: bypassFeasibility ?? false,
        },
        timeoutMs: 120_000,
      })
    },
  })
}

/** 最近历史对比列表（契约 §5.2）：文档名 · 维度数 · 对齐分 · 时间 */
export function useCompareListApi(limit = 20) {
  return useQuery<CompareSummary[]>({
    queryKey: ['compare', 'list', limit],
    queryFn: async () => {
      if (API_MODE === 'mock') return []
      const res = await request<{ items: CompareSummary[]; count: number }>(
        '/compare',
        { query: { limit } },
      )
      return res.items
    },
    staleTime: 5_000,
  })
}

/** 历史对比回读（P-08）：GET /api/compare/{id}，还原整页结果 */
export function useCompareByIdApi(id: string | null | undefined) {
  return useQuery<ComparisonResult & { id?: string; created_at?: string }>({
    queryKey: ['compare', 'detail', id],
    enabled: !!id,
    queryFn: async () => {
      if (API_MODE === 'mock') throw new Error('未连接后端：对比记录不可用')
      return request<ComparisonResult & { id?: string; created_at?: string }>(
        `/compare/${id}`,
      )
    },
  })
}
