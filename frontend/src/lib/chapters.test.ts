import { describe, expect, it } from 'vitest'
import {
  normalizeChapterTree,
  defaultExpandedIds,
  flattenTree,
  findChapter,
  summaryNeedsToggle,
  chapterPageLabel,
  SUMMARY_TOGGLE_CHARS,
} from './chapters'

const raw = [
  {
    id: 'c1',
    title: '绪论',
    level: 1,
    page_start: 1,
    page_end: 5,
    chunk_count: 18,
    children: [
      { section_id: 'c1-1', title: '1.1 背景', level: 2, page_start: 2, page_end: 3, chunk_count: 6 },
    ],
  },
  { section_id: 'c2', title: '方法', level: 1, page_start: 6, page_end: 10, chunk_count: 24 },
]

describe('normalizeChapterTree（章节树归一化）', () => {
  it('兼容 id 与 section_id 主键，递归保留 children', () => {
    const tree = normalizeChapterTree(raw)
    expect(tree).toHaveLength(2)
    expect(tree[0].section_id).toBe('c1')
    expect(tree[0].children).toHaveLength(1)
    expect(tree[1].section_id).toBe('c2')
  })
})

describe('defaultExpandedIds（默认展开一级）', () => {
  it('顶层节点展开，子节点不在默认展开集合', () => {
    const tree = normalizeChapterTree(raw)
    const ids = defaultExpandedIds(tree)
    expect(ids.has('c1')).toBe(true)
    expect(ids.has('c2')).toBe(true)
    expect(ids.has('c1-1')).toBe(false)
  })
})

describe('flattenTree（折叠拍平）', () => {
  it('折叠分支时子节点不进入结果；展开时 depth 逐层递增', () => {
    const tree = normalizeChapterTree(raw)
    const collapsed = flattenTree(tree, new Set(['c1']))
    expect(collapsed.map((r) => r.node.section_id)).toEqual(['c1', 'c2'])

    const open = flattenTree(tree, new Set())
    expect(open).toHaveLength(3)
    expect(open[1].depth).toBe(1)
  })
})

describe('findChapter（深度优先查找）', () => {
  it('命中嵌套子节点，缺失返回 null', () => {
    const tree = normalizeChapterTree(raw)
    expect(findChapter(tree, 'c1-1')?.title).toBe('1.1 背景')
    expect(findChapter(tree, 'missing')).toBeNull()
  })
})

describe('summaryNeedsToggle（摘要折叠阈值判定）', () => {
  it.each([null, undefined, ''])('空值 %s → false（不渲染展开按钮）', (text) => {
    expect(summaryNeedsToggle(text)).toBe(false)
  })

  it('短于阈值 → false；超过默认阈值 → true', () => {
    expect(summaryNeedsToggle('一'.repeat(SUMMARY_TOGGLE_CHARS))).toBe(false)
    expect(summaryNeedsToggle('一'.repeat(SUMMARY_TOGGLE_CHARS + 1))).toBe(true)
  })

  it('自定义阈值生效；非法阈值按 false 处理', () => {
    expect(summaryNeedsToggle('abcdef', 3)).toBe(true)
    expect(summaryNeedsToggle('abcdef', 6)).toBe(false)
    expect(summaryNeedsToggle('abcdef', NaN)).toBe(false)
    expect(summaryNeedsToggle('abcdef', 0)).toBe(false)
  })
})

describe('chapterPageLabel（章节页码标签）', () => {
  it.each([
    [12, 15, 'p.12–15'],
    [12, null, 'p.12'],
    [12, 12, 'p.12'],
    [null, 15, '—'],
    [null, null, '—'],
  ])('start=%s end=%s → %s', (start, end, expected) => {
    expect(chapterPageLabel(start, end)).toBe(expected)
  })
})
