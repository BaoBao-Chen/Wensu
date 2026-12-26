import type { SseFrame } from '@/api/sse'
import type { JobProgressPayload } from '@/api/types'

export type JobPhase = 'idle' | 'running' | 'done' | 'failed'

export interface JobState {
  jobId: string
  docId: string | null
  filename: string
  phase: JobPhase
  stage: string
  progress: number
  message: string | null
  error: string | null
}

/** 后端阶段名 → 中文展示文案；未覆盖的阶段名原样展示 */
const STAGE_LABELS: Record<string, string> = {
  pending: '排队中',
  parse: '解析文档',
  parsing: '解析文档',
  clean: '清洗正文',
  cleaning: '清洗正文',
  chunk: '切分片段',
  chunking: '切分片段',
  embed: '向量化',
  embedding: '向量化',
  index: '写入索引',
  indexed: '已完成',
  failed: '解析失败',
}

export function stageLabel(stage: string | null | undefined): string {
  if (!stage) return '处理中'
  return STAGE_LABELS[stage] ?? stage
}

export function clampProgress(value: number | null | undefined): number {
  if (value == null || Number.isNaN(value)) return 0
  return Math.max(0, Math.min(100, Math.round(value)))
}

export function createJobState(
  jobId: string,
  filename: string,
  docId: string | null = null,
): JobState {
  return {
    jobId,
    docId,
    filename,
    phase: 'running',
    stage: 'pending',
    progress: 0,
    message: null,
    error: null,
  }
}

/**
 * 把 jobs/{job_id}/stream 的 SSE 帧归并到任务状态。
 * 事件：stage / progress（进度更新）、done（完成）、error（失败）。
 * 已失败的任务不被后续进度帧覆盖为成功。
 */
export function reduceJobEvent(state: JobState, frame: SseFrame): JobState {
  const data = (frame.data ?? {}) as JobProgressPayload
  switch (frame.event) {
    case 'stage':
    case 'progress':
      return {
        ...state,
        phase: state.phase === 'failed' ? 'failed' : 'running',
        stage: data.stage ?? state.stage,
        progress: clampProgress(data.progress ?? state.progress),
        message: data.message ?? state.message,
        docId: data.doc_id ?? state.docId,
      }
    case 'done':
      return {
        ...state,
        phase: 'done',
        stage: 'indexed',
        progress: 100,
        message: data.message ?? '解析完成',
        docId: data.doc_id ?? state.docId,
        error: null,
      }
    case 'error':
      return {
        ...state,
        phase: 'failed',
        error: data.error ?? data.message ?? '解析失败',
        message: data.message ?? null,
      }
    default:
      return state
  }
}

/** 失败任务重试：保留句柄与文件名，回到运行态由调用方重新挂流 */
export function resetForRetry(state: JobState): JobState {
  return {
    ...state,
    phase: 'running',
    progress: 0,
    message: null,
    error: null,
  }
}
