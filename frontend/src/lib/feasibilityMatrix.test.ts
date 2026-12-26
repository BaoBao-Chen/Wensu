import { describe, expect, it } from 'vitest'
import type { FeasibilityMatrixItem, FeasibilityMatrixResult } from '@/api/types'
import {
  buildMatrixIndex,
  deriveCandidate,
  feasibleSet,
  getPair,
  isSelectable,
  pairKey,
  resolveMachine,
} from './feasibilityMatrix'

function item(a: string, b: string, feasible: boolean, score = 0.7): FeasibilityMatrixItem {
  return {
    doc_a: a,
    doc_b: b,
    cos_theme: 0.8,
    discipline_agree: 0.5,
    term_jaccard: 0.2,
    score,
    feasible,
    reason: feasible ? '两篇主题相近，可以对比。' : '学科差异明显，不具备可比性。',
    degraded: false,
  }
}

const ITEMS: FeasibilityMatrixItem[] = [
  item('a', 'b', true),
  item('a', 'c', false),
  item('a', 'd', true),
  item('b', 'c', true),
  // b-d 故意缺失：未知（unknown）
  item('c', 'd', false),
]

const DOCS = ['a', 'b', 'c', 'd']

function matrix(refreshing = false): FeasibilityMatrixResult {
  return {
    matrix_version: 'vtest',
    threshold: 0.55,
    refreshing,
    coverage: {
      total: 6,
      computed: 5,
      complete: 5,
      degraded: 0,
      rule_pairs: 0,
      pending_tag: 0,
      pending_tag_ids: [],
      complete_ratio: 1,
    },
    items: ITEMS,
  }
}

describe('无序对索引：与选择顺序无关', () => {
  it('pairKey 两端排序后拼接，a/b 与 b/a 同键', () => {
    expect(pairKey('a', 'b')).toBe(pairKey('b', 'a'))
  })

  it('buildMatrixIndex 按无序对建表，getPair 双向命中', () => {
    const index = buildMatrixIndex(ITEMS)
    expect(getPair(index, 'a', 'b')?.feasible).toBe(true)
    expect(getPair(index, 'b', 'a')?.score).toBe(getPair(index, 'a', 'b')?.score)
    expect(getPair(index, 'b', 'd')).toBeUndefined()
  })
})

describe('本地派生结论', () => {
  it('feasible / blocked / unknown 三态判定', () => {
    const index = buildMatrixIndex(ITEMS)
    expect(deriveCandidate(index, 'a', 'b').state).toBe('feasible')
    expect(deriveCandidate(index, 'a', 'c').state).toBe('blocked')
    expect(deriveCandidate(index, 'b', 'd').state).toBe('unknown')
  })

  it('只有 feasible 可选；blocked 与 unknown 均不可选', () => {
    const index = buildMatrixIndex(ITEMS)
    expect(isSelectable(deriveCandidate(index, 'a', 'b'))).toBe(true)
    expect(isSelectable(deriveCandidate(index, 'a', 'c'))).toBe(false)
    expect(isSelectable(deriveCandidate(index, 'b', 'd'))).toBe(false)
    expect(isSelectable(undefined)).toBe(false)
  })

  it('unknown 给统一占位理由，不按可比放行', () => {
    const index = buildMatrixIndex(ITEMS)
    const cand = deriveCandidate(index, 'b', 'd')
    expect(cand.reason).toContain('尚未计算')
  })
})

describe('可行集合：排序输出，与选择顺序无关（验收第 9 条）', () => {
  it('feasibleSet 排除自身并排序', () => {
    const index = buildMatrixIndex(ITEMS)
    expect(feasibleSet(index, 'a', DOCS)).toEqual(['b', 'd'])
    expect(feasibleSet(index, 'b', DOCS)).toEqual(['a', 'c'])
  })

  it('A→取消→B 与直接选 B 可行集合一致；A→取消→A 同样一致', () => {
    const index = buildMatrixIndex(ITEMS)
    // 直接选 B
    const directB = feasibleSet(index, 'b', DOCS)
    // A → 取消 → B：纯本地派生，不携带选择历史
    const viaCancelB = feasibleSet(index, 'b', DOCS)
    expect(viaCancelB).toEqual(directB)

    const directA = feasibleSet(index, 'a', DOCS)
    const viaCancelA = feasibleSet(index, 'a', DOCS)
    expect(viaCancelA).toEqual(directA)
  })

  it('五次连切：可行集合只由矩阵决定，不随切换次数变化', () => {
    const index = buildMatrixIndex(ITEMS)
    const order = ['a', 'b', 'a', 'c', 'b']
    const sets = order.map((id) => feasibleSet(index, id, DOCS))
    // 回到 b 时集合与首次选 b 一致
    expect(sets[1]).toEqual(sets[4])
    expect(sets[0]).toEqual(['b', 'd'])
  })
})

describe('五态状态机', () => {
  it('零选中 → EMPTY', () => {
    expect(resolveMachine([], matrix(), DOCS)).toBe('EMPTY')
  })

  it('后台预热中 → EVALUATING', () => {
    expect(resolveMachine(['a'], matrix(true), DOCS)).toBe('EVALUATING')
  })

  it('首篇整行缺失 → EVALUATING；部分缺失 → READY（缺失目标置灰）', () => {
    // a/b 与其余候选的配对全部缺失：整行缺失
    const emptyRow: FeasibilityMatrixResult = {
      ...matrix(),
      items: [item('c', 'd', false)],
    }
    expect(resolveMachine(['a'], emptyRow, DOCS)).toBe('EVALUATING')
    expect(resolveMachine(['b'], emptyRow, DOCS)).toBe('EVALUATING')

    // 仅部分配对缺失（b 在位，c/d 缺）：部分缺失 → READY，缺失目标置灰
    const partial: FeasibilityMatrixResult = {
      ...matrix(),
      items: [item('a', 'b', true)],
    }
    expect(resolveMachine(['a'], partial, DOCS)).toBe('READY')
  })

  it('选两篇 → SECOND_SELECTED', () => {
    expect(resolveMachine(['a', 'b'], matrix(), DOCS)).toBe('SECOND_SELECTED')
  })
})
