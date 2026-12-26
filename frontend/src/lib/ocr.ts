/**
 * OCR 文档卡片状态机（纯函数，便于单测覆盖）。
 *
 * 状态映射：
 * - ``indexed``        → 无 OCR 动作（正常问答态）；
 * - ``ocr_running``    → 进度中，按钮禁用；
 * - ``needs_ocr``      → 可触发「开始解析 / 离线缓存解析」；
 * - ``ocr_failed``     → 可「重试」；
 * - 其余上传解析中状态 → 不由 OCR 卡片接管。
 *
 * 云端不可用且无离线缓存时按钮置灰，侧注给中文原因；已有离线缓存时，
 * 即使云端不可用也可直接问答（提示文案区分）。
 */
import type { DocStatus } from '@/api/types'

export type OcrAction = 'none' | 'trigger' | 'retry' | 'running'

export interface OcrButtonInput {
  status: DocStatus | string
  hasCache: boolean
  /** 云端是否可用；null 表示尚未探测（按乐观处理，允许点击由后端兜底） */
  cloudAvailable: boolean | null
  cloudReason: string
}

export interface OcrButtonState {
  action: OcrAction
  disabled: boolean
  label: string
  /** 按钮侧注 / hover 提示（中文） */
  hint: string
}

/** 属于 OCR 分支的状态（待触发 / 进行中 / 失败） */
export function isOcrBranch(status: DocStatus | string): boolean {
  return status === 'needs_ocr' || status === 'ocr_running' || status === 'ocr_failed'
}

/** 计算 OCR 卡片按钮态 */
export function ocrButtonState(input: OcrButtonInput): OcrButtonState {
  const { status, hasCache, cloudAvailable, cloudReason } = input

  if (status === 'indexed') {
    return { action: 'none', disabled: false, label: '', hint: '' }
  }

  if (status === 'ocr_running') {
    return { action: 'running', disabled: true, label: '解析中', hint: 'OCR 任务进行中，进度实时推送' }
  }

  const cloudDown = cloudAvailable === false
  const cacheNote = hasCache ? '该文档已有离线解析缓存，可直接问答' : ''

  if (status === 'needs_ocr') {
    if (cloudDown && !hasCache) {
      return {
        action: 'trigger',
        disabled: true,
        label: '开始解析',
        hint: cloudReason || '云端 OCR 暂不可用',
      }
    }
    return {
      action: 'trigger',
      disabled: false,
      label: hasCache ? '离线缓存解析' : '开始解析',
      hint: cacheNote,
    }
  }

  if (status === 'ocr_failed') {
    if (cloudDown && !hasCache) {
      return {
        action: 'retry',
        disabled: true,
        label: '重试',
        hint: `${cloudReason || '云端 OCR 暂不可用'}${cacheNote ? `；${cacheNote}` : ''}`,
      }
    }
    return {
      action: 'retry',
      disabled: false,
      label: '重试',
      hint: cacheNote,
    }
  }

  return { action: 'none', disabled: false, label: '', hint: '' }
}

/**
 * 幂等保护：同一文档若已存在进行中的 OCR 任务，不再发起新触发。
 * 返回 true 表示应当跳过本次触发。
 */
export function shouldReuseExisting(status: DocStatus | string, existingJobId: string | null): boolean {
  return status === 'ocr_running' && Boolean(existingJobId)
}
