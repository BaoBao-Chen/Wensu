/**
 * 文档库域接口封装（L-03 / L-05 / L-08 / L-10 / L-11 / L-13 / L-14 / L-17 / L-18）
 *
 * - 列表 / 章节树仍走 ``queries.ts`` 的 ``useDocuments`` / ``useChapters``；
 * - 本文件覆盖：重命名 / 分类、视图偏好、重建索引、任务取消、章节 / 文档导出。
 */
import { API_MODE, request, requestBlob } from './http'
import { triggerDownload } from '@/lib/download'
import type { DocCategory, DocumentSummary, ViewPreference } from './types'

/** PATCH /api/documents/{doc_id}：重命名 / 改分类 */
export async function patchDocument(
  docId: string,
  body: { title?: string; category?: DocCategory | null },
): Promise<DocumentSummary> {
  return request<DocumentSummary>(`/documents/${docId}`, {
    method: 'PATCH',
    body,
  })
}

/** GET /api/documents/prefs：读取界面偏好（视图模式） */
export async function getPrefs(): Promise<ViewPreference> {
  if (API_MODE === 'mock') return { view: 'list' }
  return request<ViewPreference>('/documents/prefs')
}

/** PUT /api/documents/prefs：持久化界面偏好 */
export async function putPrefs(view: 'grid' | 'list'): Promise<ViewPreference> {
  return request<ViewPreference>('/documents/prefs', {
    method: 'PUT',
    body: { view },
  })
}

/** POST /api/documents/rebuild-index：重建索引（后台任务，进度走 jobs SSE） */
export async function rebuildIndex(): Promise<{
  job_id: string
  status: string
  documents: number
}> {
  return request<{ job_id: string; status: string; documents: number }>(
    '/documents/rebuild-index',
    { method: 'POST' },
  )
}

/** POST /api/documents/jobs/{job_id}/cancel：取消在跑的入库 / 重解析任务 */
export async function cancelJob(jobId: string): Promise<{ job_id: string; status: string }> {
  return request<{ job_id: string; status: string }>(
    `/documents/jobs/${jobId}/cancel`,
    { method: 'POST' },
  )
}

/**
 * 导出单章（EXP 域后端 ``kind=chapter``）。
 * 章节摘要由服务端按 doc_id + section_id 读缓存；前端只带定位参数。
 */
export async function exportChapter(
  docId: string,
  sectionId: string,
  format: 'md' | 'json' | 'pdf' = 'md',
): Promise<void> {
  const { blob, filename } = await requestBlob('/export', {
    method: 'POST',
    body: {
      kind: 'chapter',
      doc_id: docId,
      section_id: sectionId,
      scope: 'chapter',
      format,
      question: '',
      answer: '',
      citations: [],
    },
  })
  triggerDownload(blob, filename)
}

/** 导出整篇文档（EXP 域后端 ``kind=document``） */
export async function exportDocument(
  docId: string,
  format: 'md' | 'json' | 'pdf' = 'md',
): Promise<void> {
  const { blob, filename } = await requestBlob('/export', {
    method: 'POST',
    body: {
      kind: 'document',
      doc_id: docId,
      scope: 'document',
      format,
      question: '',
      answer: '',
      citations: [],
    },
  })
  triggerDownload(blob, filename)
}
