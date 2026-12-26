import { describe, expect, it } from 'vitest'
import type { DocStatus } from '@/api/types'
import {
  buildLibrarySearchParams,
  clampPage,
  isPdfDoc,
  normalizeOrder,
  parsePageParam,
  segIndexForStatus,
  statusForSegIndex,
  totalPagesFor,
} from './libraryPlanFixes'

const SEG_STATUSES: (DocStatus | undefined)[] = [
  undefined,
  'indexed',
  'needs_ocr',
  'parsing',
  'failed',
]

describe('parsePageParam（非法 page 参数归一化）', () => {
  it.each([null, undefined, '', '   ', 'abc', '-1', '1.5', '0', '1e3', '+2', '9999999999999'])(
    '%s → null（回落第 1 页并清洗 URL）',
    (raw) => {
      expect(parsePageParam(raw)).toBeNull()
    },
  )

  it.each([
    ['1', 1],
    ['100', 100],
    ['4', 4],
  ])('%s → %i（合法正整数）', (raw, expected) => {
    expect(parsePageParam(raw)).toBe(expected)
  })
})

describe('totalPagesFor（最大页数）', () => {
  it.each([
    [32, 10, 4],
    [21, 10, 3],
    [20, 10, 2],
    [1, 10, 1],
    [0, 10, 1],
    [null, 10, 1],
    [undefined, 10, 1],
    [-5, 10, 1],
  ])('total=%s size=%s → %i 页', (total, size, expected) => {
    expect(totalPagesFor(total, size)).toBe(expected)
  })
})

describe('clampPage（页码钳制）', () => {
  it('page=999999 越界回落到最后一页（32 篇 / 10 篇每页 → 4 页）', () => {
    expect(clampPage(999999, 32, 10)).toBe(4)
  })

  it.each([
    [NaN, 32, 10, 1],
    [-1, 32, 10, 1],
    [0, 32, 10, 1],
    [1, 32, 10, 1],
    [3, 32, 10, 3],
    [9, 20, 10, 2],
    [5, 0, 10, 1],
  ])('page=%s total=%s size=%s → %i', (page, total, size, expected) => {
    expect(clampPage(page, total, size)).toBe(expected)
  })
})

describe('isPdfDoc（PDF 内联判定）', () => {
  it('file_type=pdf 视为 PDF', () => {
    expect(isPdfDoc('pdf', 'a.docx', 'b.docx')).toBe(true)
  })

  it('文件名后缀 .pdf（含大写）视为 PDF', () => {
    expect(isPdfDoc('docx', 'Report.PDF', '其他')).toBe(true)
    expect(isPdfDoc(undefined, '', '论文.pdf')).toBe(true)
  })

  it('docx / md / html / htm / svg 均非 PDF，走下载链路', () => {
    expect(isPdfDoc('docx', 'a.docx', 'a.docx')).toBe(false)
    expect(isPdfDoc('md', 'a.md', 'a.md')).toBe(false)
    expect(isPdfDoc('html', 'x.html', 'x.html')).toBe(false)
    expect(isPdfDoc('htm', 'y.htm', 'y.htm')).toBe(false)
    expect(isPdfDoc('svg', 'z.svg', 'z.svg')).toBe(false)
  })
})

describe('normalizeOrder（排序方向归一化）', () => {
  it.each([
    ['asc', 'asc'],
    ['desc', 'desc'],
    [null, 'desc'],
    [undefined, 'desc'],
    ['banana', 'desc'],
  ])('%s → %s', (raw, expected) => {
    expect(normalizeOrder(raw)).toBe(expected)
  })
})

describe('segIndexForStatus / statusForSegIndex（分段往返）', () => {
  it('已知状态映射到对应索引，未知状态回退 0', () => {
    expect(segIndexForStatus('indexed', SEG_STATUSES)).toBe(1)
    expect(segIndexForStatus('needs_ocr', SEG_STATUSES)).toBe(2)
    expect(segIndexForStatus(undefined, SEG_STATUSES)).toBe(0)
    expect(segIndexForStatus('ocr_running', SEG_STATUSES)).toBe(0)
  })

  it('索引往返一致，越界回退 undefined（全部）', () => {
    expect(statusForSegIndex(1, SEG_STATUSES)).toBe('indexed')
    expect(statusForSegIndex(0, SEG_STATUSES)).toBeUndefined()
    expect(statusForSegIndex(99, SEG_STATUSES)).toBeUndefined()
    expect(statusForSegIndex(-1, SEG_STATUSES)).toBeUndefined()
  })
})

describe('buildLibrarySearchParams（筛选条件写 URL）', () => {
  it('保留既有 ?doc= 参数，空筛选不写脏键', () => {
    const prev = new URLSearchParams('doc=abc123&page=3')
    const next = buildLibrarySearchParams(prev, {
      keyword: '',
      segStatus: undefined,
      order: 'desc',
      resetPage: false,
    })
    expect(next.get('doc')).toBe('abc123')
    expect(next.has('keyword')).toBe(false)
    expect(next.has('seg')).toBe(false)
    expect(next.has('order')).toBe(false)
    expect(next.get('page')).toBe('3')
  })

  it('关键词 / 分段 / 升序写入 URL；resetPage 时删除 page', () => {
    const prev = new URLSearchParams('doc=abc123&page=2')
    const next = buildLibrarySearchParams(prev, {
      keyword: '  毕设  ',
      segStatus: 'indexed',
      order: 'asc',
      resetPage: true,
    })
    expect(next.get('keyword')).toBe('毕设')
    expect(next.get('seg')).toBe('indexed')
    expect(next.get('order')).toBe('asc')
    expect(next.has('page')).toBe(false)
    expect(next.get('doc')).toBe('abc123')
  })

  it('resetPage=false 时保留当前 page', () => {
    const prev = new URLSearchParams('page=4')
    const next = buildLibrarySearchParams(prev, {
      keyword: '论文',
      segStatus: 'failed',
      order: 'asc',
      resetPage: false,
    })
    expect(next.get('page')).toBe('4')
  })
})
