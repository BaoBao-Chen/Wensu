import { describe, expect, it } from 'vitest'
import type { FeasibilityMatrixItem, FeasibilityMatrixResult } from '@/api/types'
import {
  canAddDoc,
  isDocReady,
  MAX_COMPARE_DOCS,
  statusBlockReason,
} from './compareSelection'

function item(a: string, b: string, feasible: boolean): FeasibilityMatrixItem {
  return {
    doc_a: a,
    doc_b: b,
    cos_theme: 0.8,
    discipline_agree: 0.5,
    term_jaccard: 0.2,
    score: 0.7,
    feasible,
    reason: feasible ? '两篇主题相近，可以对比。' : '学科差异明显，不具备可比性。',
    degraded: false,
  }
}

// a-b 可比；a-c 不可比；a-d 可比；b-c 可比；b-d 缺失（unknown）；c-d 不可比
const ITEMS: FeasibilityMatrixItem[] = [
  item('a', 'b', true),
  item('a', 'c', false),
  item('a', 'd', true),
  item('b', 'c', true),
  item('c', 'd', false),
]

function matrix(): FeasibilityMatrixResult {
  return {
    matrix_version: 'vtest',
    threshold: 0.55,
    refreshing: false,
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

describe('MAX_COMPARE_DOCS', () => {
  it('与后端 compare_max_docs 对齐为 4', () => {
    expect(MAX_COMPARE_DOCS).toBe(4)
  })
})

describe('isDocReady', () => {
  it('只有 indexed 视为就绪', () => {
    expect(isDocReady('indexed')).toBe(true)
    for (const s of [
      'pending',
      'parsing',
      'cleaning',
      'chunking',
      'embedding',
      'failed',
      'needs_ocr',
      'ocr_running',
      'ocr_failed',
    ] as const) {
      expect(isDocReady(s)).toBe(false)
    }
    expect(isDocReady(undefined)).toBe(false)
    expect(isDocReady(null)).toBe(false)
  })
})

describe('statusBlockReason', () => {
  it('失败类状态返回中文失败原因，解析中返回处理中原因', () => {
    expect(statusBlockReason('failed')).toContain('解析失败')
    expect(statusBlockReason('ocr_failed')).toContain('解析失败')
    expect(statusBlockReason('needs_ocr')).toContain('OCR')
    expect(statusBlockReason('parsing')).toContain('解析处理中')
    expect(statusBlockReason(undefined)).not.toBe('')
  })
})

describe('canAddDoc（M-049：空选择首篇也拦截非就绪文档）', () => {
  it('空选择时，indexed 文档可作为首篇加入', () => {
    const check = canAddDoc({ targetId: 'b', targetStatus: 'indexed', selected: [], matrix: matrix() })
    expect(check.ok).toBe(true)
    expect(check.reason).toBe('')
  })

  it('空选择时，failed 文档不能作为首篇加入（首篇未做 isSelectable 拦截的漏洞已修）', () => {
    const check = canAddDoc({ targetId: 'x', targetStatus: 'failed', selected: [], matrix: matrix() })
    expect(check.ok).toBe(false)
    expect(check.reason).not.toBe('')
  })

  it('空选择时，pending 解析中文档不能作为首篇加入', () => {
    const check = canAddDoc({ targetId: 'x', targetStatus: 'pending', selected: [], matrix: matrix() })
    expect(check.ok).toBe(false)
  })

  it('已选一篇时，blocked pair（a-c）被拦截并带后端理由', () => {
    const check = canAddDoc({ targetId: 'c', targetStatus: 'indexed', selected: ['a'], matrix: matrix() })
    expect(check.ok).toBe(false)
    expect(check.reason).toContain('学科差异')
  })

  it('已选一篇时，unknown pair（b-d 缺失）被拦截', () => {
    const check = canAddDoc({ targetId: 'd', targetStatus: 'indexed', selected: ['b'], matrix: matrix() })
    expect(check.ok).toBe(false)
    expect(check.reason).not.toBe('')
  })

  it('已选一篇时，feasible pair（a-b / a-d）放行', () => {
    expect(
      canAddDoc({ targetId: 'b', targetStatus: 'indexed', selected: ['a'], matrix: matrix() }).ok,
    ).toBe(true)
    expect(
      canAddDoc({ targetId: 'd', targetStatus: 'indexed', selected: ['a'], matrix: matrix() }).ok,
    ).toBe(true)
  })

  it('矩阵为空时，就绪文档首篇仍放行，不被误杀', () => {
    const check = canAddDoc({ targetId: 'z', targetStatus: 'indexed', selected: [], matrix: null })
    expect(check.ok).toBe(true)
  })
})
