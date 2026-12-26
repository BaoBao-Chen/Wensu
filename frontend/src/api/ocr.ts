/**
 * 半自动 OCR 触发接口封装。
 *
 * - 文档状态映射：GET /api/documents/ocr-status（status + 离线缓存命中）；
 * - 云端可达性：GET /api/ocr/status；
 * - 显式触发：POST /api/documents/{doc_id}/ocr；
 * - 进度流复用既有 jobs SSE 帧结构（stage / progress / done / error）。
 */
import { API_BASE, API_MODE, request } from './http'
import { getStream, type StreamHandlers } from './sse'
import type { OcrStatusMap, OcrCloudStatus, OcrTriggerResult } from './types'

/** 拉取文档 OCR 状态映射（doc_id → status / has_cache / ocr_job_id） */
export async function fetchOcrStatus(): Promise<OcrStatusMap> {
  if (API_MODE === 'mock') return { items: {}, total: 0 }
  return request<OcrStatusMap>('/documents/ocr-status')
}

/** 拉取云端 OCR 可达性探测结果（不可用时按钮置灰 + 中文原因） */
export async function fetchOcrCloud(): Promise<OcrCloudStatus> {
  if (API_MODE === 'mock') {
    return { configured: false, available: false, retryable: false, reason: 'mock 模式', provider: '' }
  }
  return request<OcrCloudStatus>('/ocr/status')
}

/** 显式触发 OCR 异步任务（幂等：同一文档已有 running 任务时复用句柄） */
export async function triggerOcr(docId: string): Promise<OcrTriggerResult> {
  return request<OcrTriggerResult>(`/documents/${docId}/ocr`, { method: 'POST' })
}

/** 挂接 OCR 任务 SSE 进度流（GET /api/ocr/jobs/{job_id}/stream） */
export function streamOcrJob(jobId: string, handlers: StreamHandlers): { abort: () => void } {
  if (API_MODE === 'mock') {
    return { abort: () => undefined }
  }
  return getStream(`${API_BASE}/ocr/jobs/${jobId}/stream`, handlers)
}
