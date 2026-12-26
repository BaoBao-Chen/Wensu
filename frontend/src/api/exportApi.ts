/**
 * 导出域接口（E-01 ~ E-06，L-05 / L-11）
 *
 * - 会话历史打包：POST /api/export/conversations（zip / md / pdf 流）
 * - 弹窗预览：GET  /api/export/conversations/preview（真实会话清单 + 粗估体积）
 * - 章节 / 文档摘要导出：POST /api/export（kind=chapter / document，供文档库域调用）
 */
import { API_MODE, request, requestBlob } from './http'
import type { ConversationExportRequest, ExportPayload } from './types'

/** 弹窗预览中的一条会话 */
export interface ConversationPreviewItem {
  conversation_id: string
  title: string
  message_count: number
  citation_count: number
  updated_at: string
}

/** 弹窗预览响应 */
export interface ConversationPreview {
  items: ConversationPreviewItem[]
  total: number
  /** 压缩后估算体积（KB，后端基于真实序列化 UTF-8 字节 × 经验压缩率估算） */
  estimated_kb: number
  /** 未压缩 UTF-8 字节估算体积（KB），与实际解压字节口径一致 */
  estimated_uncompressed_kb?: number
  /** 估算口径说明 */
  estimate_basis?: string
}

/**
 * 拉取弹窗预览清单（真实数据，不写死）。
 * scope=current 带当前会话 id；scope=selected 带勾选 id；all 不带 id。
 */
export async function fetchConversationPreview(
  scope: 'current' | 'selected' | 'all',
  currentId?: string | null,
  ids?: string[],
): Promise<ConversationPreview> {
  if (API_MODE === 'mock') return { items: [], total: 0, estimated_kb: 0 }
  return request<ConversationPreview>('/export/conversations/preview', {
    query: {
      scope,
      current_id: currentId ?? undefined,
      ids: ids && ids.length ? ids.join(',') : undefined,
    },
  })
}

/** 会话历史打包导出：返回 blob 与后端给的文件名，由调用方落盘 */
export async function exportConversations(
  payload: ConversationExportRequest,
): Promise<{ blob: Blob; filename: string }> {
  return requestBlob('/export/conversations', { method: 'POST', body: payload })
}

/**
 * 通用导出（问答 / 对比 / 章节 / 文档）：POST /api/export。
 * 文档库域「导出本章」「卡片导出」通过此函数下载 chapter / document 产物。
 */
export async function exportPayload(
  payload: ExportPayload,
): Promise<{ blob: Blob; filename: string }> {
  return requestBlob('/export', { method: 'POST', body: payload })
}

/** 组装会话打包请求体（类型与后端 ConversationExportRequest 对齐） */
export function buildConversationPayload(opts: {
  scope: 'current' | 'selected' | 'all'
  conversationIds: string[]
  format: 'json' | 'markdown' | 'pdf'
  include: { citations: boolean; retrieval: boolean; verification: boolean; metadata: boolean }
}): ConversationExportRequest {
  return {
    scope: opts.scope,
    conversation_ids: opts.conversationIds,
    format: opts.format,
    include: { ...opts.include },
  }
}
