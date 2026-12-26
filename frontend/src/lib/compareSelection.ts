/**
 * 跨文档对比 · 选择守卫纯函数（M-048 / M-049 / M-062）
 *
 * 与组件、单测共同引用，便于在基线全 indexed（无实弹 blocked 数据）时用假候选验证逻辑路径。
 * 口径：
 * - 只有 `indexed` 状态的文档可进入对比槽位（解析中 / 失败 / 待 OCR 等一律拦截）；
 * - 已有首篇时，按矩阵 pair 结论判断 blocked / unknown 是否拦截；
 * - 空选择（首篇）不做 pair 可比性拦截——首篇本身不受 pair 结论约束；
 * - 上限（MAX_COMPARE_DOCS=4）与去重由 store 与组件层负责，本模块只做可选性判断。
 */
import type { DocStatus, FeasibilityMatrixResult } from '@/api/types'
import {
  buildMatrixIndex,
  deriveCandidate,
  type DerivedCandidate,
} from './feasibilityMatrix'

/** 一次最多勾选的文档数（与后端 compare_max_docs、uiStore MAX_COMPARE_DOCS 对齐） */
export const MAX_COMPARE_DOCS = 4

/** 文档处于可对比的就绪状态：仅 indexed 可入槽位 */
export function isDocReady(status: DocStatus | null | undefined): boolean {
  return status === 'indexed'
}

export interface SelectionCheck {
  ok: boolean
  /** 不可加入时的中文原因提示；可加入时为空串 */
  reason: string
}

/** 非就绪状态 → 中文拦截原因 */
export function statusBlockReason(status: DocStatus | null | undefined): string {
  switch (status) {
    case 'failed':
    case 'ocr_failed':
      return '文档解析失败，需重新上传后再加入对比。'
    case 'needs_ocr':
      return '扫描件待 OCR 识别，完成后可加入对比。'
    case 'ocr_running':
      return 'OCR 处理中，请稍候再试。'
    case 'pending':
    case 'parsing':
    case 'cleaning':
    case 'chunking':
    case 'embedding':
      return '文档正在解析处理中，请等待完成后再加入对比。'
    default:
      return '当前文档状态不可选，请选择已解析完成的文档。'
  }
}

/** 派生某篇与首篇的矩阵 pair 结论（本地索引查表，不发请求） */
export function pairCandidate(
  matrix: FeasibilityMatrixResult | null,
  firstDocId: string,
  targetId: string,
): DerivedCandidate {
  return deriveCandidate(buildMatrixIndex(matrix?.items), firstDocId, targetId)
}

export interface CanAddArgs {
  targetId: string
  targetStatus: DocStatus | null | undefined
  /** 当前已选 doc_id 列表（不含待加入目标） */
  selected: string[]
  matrix: FeasibilityMatrixResult | null
}

/**
 * 判断目标文档能否加入当前选择集合。
 *
 * 注意：
 * - 已在 selected 中的取消分支由调用方处理，本函数不判拦截；
 * - 文档状态非 indexed：不论 selected.length 是 0 还是 1，统一拦截（M-049 首篇漏洞）；
 * - 仅当已选一篇时才按矩阵 pair 结论拦截 blocked / unknown；
 * - EVALUATING（整行缺失 / 预热中）的短暂状态由组件层提前放行，避免误杀正常文档。
 */
export function canAddDoc({
  targetId,
  targetStatus,
  selected,
  matrix,
}: CanAddArgs): SelectionCheck {
  if (!isDocReady(targetStatus)) {
    return { ok: false, reason: statusBlockReason(targetStatus) }
  }
  if (selected.length === 1) {
    const cand = pairCandidate(matrix, selected[0], targetId)
    if (cand.state === 'blocked') {
      return { ok: false, reason: cand.reason || '该文档与当前所选文档不可比。' }
    }
    if (cand.state === 'unknown') {
      return { ok: false, reason: cand.reason || '该篇与首篇的可比性尚未计算完成，请稍候再试。' }
    }
  }
  return { ok: true, reason: '' }
}
