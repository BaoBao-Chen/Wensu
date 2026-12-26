/**
 * 整矩阵本地派生：进页面拉一次 GET /matrix，切换首篇只在本地索引里查派生结论。
 *
 * 口径（与后端 /matrix 契约对齐）：
 * - 矩阵一次拉全 465 对；前端按无序对建索引，切首篇不再发请求。
 * - ``unknown``：该对在矩阵中缺失（后台预热尚未覆盖该行 / 整行缺失）。
 *   整行缺失才进 EVALUATING；部分缺失把缺失目标置灰为 unknown，绝不按可比放行。
 * - ``blocked``：矩阵有结论且 ``feasible=false``，不可选。
 * - ``feasible``：矩阵有结论且 ``feasible=true``，可选。
 * - ``degraded``（至少一端标签缺失）只是结论标记，不影响可选判定；rule 派生不算 degraded。
 *
 * 注意：这里不存“按首篇”的请求级缓存（旧 leftDocId 缓存已移除），候选集合完全由矩阵派生，
 * 因此可行集合与选择顺序无关（验收第 9 条）。
 */
import type { FeasibilityMatrixItem, FeasibilityMatrixResult } from '@/api/types'

/** 无序对键：两端 id 排序后拼接，与选择顺序无关 */
export function pairKey(a: string, b: string): string {
  return a < b ? `${a}::${b}` : `${b}::${a}`
}

/** 矩阵条目 → 无序对索引表 */
export function buildMatrixIndex(
  items: FeasibilityMatrixItem[] | undefined,
): Map<string, FeasibilityMatrixItem> {
  const index = new Map<string, FeasibilityMatrixItem>()
  for (const item of items ?? []) {
    index.set(pairKey(item.doc_a, item.doc_b), item)
  }
  return index
}

/** 查一对；缺失返回 undefined */
export function getPair(
  index: Map<string, FeasibilityMatrixItem>,
  a: string,
  b: string,
): FeasibilityMatrixItem | undefined {
  return index.get(pairKey(a, b))
}

export type CandidateState = 'feasible' | 'blocked' | 'unknown'

export interface DerivedCandidate {
  state: CandidateState
  verdict?: FeasibilityMatrixItem
  /** 卡片 hover / 置灰提示理由；unknown 时给统一占位文案 */
  reason: string
}

const UNKNOWN_REASON = '该篇与首篇的可比性尚未计算完成，请稍候再试。'

/** 派生单对结论：本地索引查表，不发请求 */
export function deriveCandidate(
  index: Map<string, FeasibilityMatrixItem>,
  a: string,
  b: string,
): DerivedCandidate {
  const verdict = getPair(index, a, b)
  if (verdict == null) return { state: 'unknown', reason: UNKNOWN_REASON }
  if (verdict.feasible) return { state: 'feasible', verdict, reason: verdict.reason }
  return { state: 'blocked', verdict, reason: verdict.reason }
}

/** 卡片是否可选中：只有矩阵明确判为可比才可选 */
export function isSelectable(cand: DerivedCandidate | undefined): boolean {
  return cand?.state === 'feasible'
}

/** 首篇在其余候选中的可行集合（排序输出，与选择顺序无关） */
export function feasibleSet(
  index: Map<string, FeasibilityMatrixItem>,
  firstDocId: string,
  others: string[],
): string[] {
  return others
    .filter((id) => id !== firstDocId)
    .filter((id) => getPair(index, firstDocId, id)?.feasible === true)
    .sort()
}

/** 五态状态机的选择态（REFUSED 为选中两篇后的覆盖视图，单独派生） */
export type CompareMachine = 'EMPTY' | 'EVALUATING' | 'READY' | 'SECOND_SELECTED'

/** 首篇整行是否缺失：与其余候选的配对全部不在矩阵中 */
function wholeRowMissing(
  index: Map<string, FeasibilityMatrixItem>,
  firstDocId: string,
  others: string[],
): boolean {
  const rest = others.filter((id) => id !== firstDocId)
  if (rest.length === 0) return false
  return rest.every((id) => getPair(index, firstDocId, id) == null)
}

/**
 * 解析当前选择态：
 * - 零选中 → EMPTY；
 * - 后台预热进行中，或首篇整行缺失 → EVALUATING；
 * - 选一篇（含部分行缺失，缺失目标置灰）→ READY；
 * - 选两篇 → SECOND_SELECTED。
 */
export function resolveMachine(
  selected: string[],
  matrix: FeasibilityMatrixResult | null,
  allDocIds: string[],
): CompareMachine {
  if (selected.length === 0) return 'EMPTY'
  const index = buildMatrixIndex(matrix?.items)
  if (matrix?.refreshing || wholeRowMissing(index, selected[0], allDocIds)) return 'EVALUATING'
  if (selected.length === 1) return 'READY'
  return 'SECOND_SELECTED'
}
