import { describe, expect, it } from 'vitest'
import {
  clampPage,
  docIdTail,
  duplicateSelectedNames,
  renameUnchanged,
  visibleSelectedIds,
} from './histCmpPlanFixes'

describe('visibleSelectedIds（M-026：批量操作只作用于可见勾选交集）', () => {
  it('只保留当前可见集合中的勾选 id，隐藏 id 被裁掉', () => {
    const visible = new Set(['a', 'b', 'c'])
    expect(visibleSelectedIds(['a', 'x', 'b'], visible)).toEqual(['a', 'b'])
  })

  it('可见集为空时返回空数组', () => {
    expect(visibleSelectedIds(['a', 'b'], new Set())).toEqual([])
  })

  it('保持入参顺序，不做去重之外的重排', () => {
    const visible = new Set(['c', 'a'])
    expect(visibleSelectedIds(['a', 'c', 'a'], visible)).toEqual(['a', 'c', 'a'])
  })
})

describe('clampPage（M-025：页码越界钳制）', () => {
  it('小于 1 收敛到 1', () => {
    expect(clampPage(0, 5)).toBe(1)
    expect(clampPage(-3, 5)).toBe(1)
  })
  it('超过总页数收敛到 totalPages', () => {
    expect(clampPage(99, 3)).toBe(3)
  })
  it('合法页码保持不变', () => {
    expect(clampPage(2, 3)).toBe(2)
  })
  it('NaN 归 1，totalPages 非法时至少 1', () => {
    expect(clampPage(NaN, 4)).toBe(1)
    expect(clampPage(2, 0)).toBe(1)
  })
})

describe('renameUnchanged（M-059：无变化不发 PATCH）', () => {
  it('trim 后相同视为未修改', () => {
    expect(renameUnchanged('  标题  ', '标题')).toBe(true)
  })
  it('trim 后不同视为有修改', () => {
    expect(renameUnchanged('新标题', '旧标题')).toBe(false)
  })
})

describe('duplicateSelectedNames（M-062：已选中的同名文档提示）', () => {
  const docs = [
    { doc_id: 'c74d51591eec', doc_name: '恋爱原因_傅佐东.pdf' },
    { doc_id: '869de11cc1d3', doc_name: '恋爱原因_傅佐东.pdf' },
    { doc_id: 'doc-001', doc_name: '另一篇.pdf' },
  ]

  it('同名不同 id 被识别为重复标题', () => {
    expect(duplicateSelectedNames(['c74d51591eec', '869de11cc1d3'], docs)).toEqual([
      '恋爱原因_傅佐东.pdf',
    ])
  })

  it('只选一篇同名时不提示', () => {
    expect(duplicateSelectedNames(['c74d51591eec'], docs)).toEqual([])
  })

  it('悬空 id 忽略不计', () => {
    expect(duplicateSelectedNames(['ghost', 'doc-001'], docs)).toEqual([])
  })
})

describe('docIdTail（M-062：同名区分尾号）', () => {
  it('返回后 6 位', () => {
    expect(docIdTail('c74d51591eec')).toBe('591eec')
    expect(docIdTail('869de11cc1d3')).toBe('1cc1d3')
  })
})
