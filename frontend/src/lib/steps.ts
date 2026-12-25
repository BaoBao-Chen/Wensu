import type { RetrievalStep } from '@/api/types'

/**
 * 按 step id 合并两段 steps 帧（两段式回填）。
 *
 * - 同 id：后帧覆盖先帧的字段（实测耗时回填更新）；
 * - 顺序：保留先帧已有顺序，后帧出现的新 id 追加到末尾；
 * - 不做去重以外的排序，渲染顺序以后端首帧为准。
 */
export function upsertSteps(
  current: RetrievalStep[],
  incoming: RetrievalStep[],
): RetrievalStep[] {
  const map = new Map<string, RetrievalStep>(current.map((s) => [s.id, s]))
  for (const step of incoming) {
    map.set(step.id, { ...map.get(step.id), ...step })
  }
  return [...map.values()]
}
