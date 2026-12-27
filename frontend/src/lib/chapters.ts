import type { ChapterNode } from '@/api/types'

/** 后端章节树原始形态：主键可能是 section_id 或 id，层级可能由 children 直接嵌套 */
export interface RawChapter {
  id?: string
  section_id?: string
  parent_id?: string | null
  title?: string
  level?: number
  page_start?: number | null
  page_end?: number | null
  char_count?: number | null
  chunk_count?: number
  has_summary?: boolean
  summary?: string | null
  children?: RawChapter[]
}

function normalizeNode(raw: RawChapter, level: number): ChapterNode {
  const childLevel = raw.level ?? level
  return {
    section_id: raw.section_id ?? raw.id ?? '',
    parent_id: raw.parent_id ?? null,
    title: raw.title ?? '未命名章节',
    level: childLevel,
    page_start: raw.page_start ?? null,
    page_end: raw.page_end ?? null,
    char_count: raw.char_count ?? null,
    chunk_count: raw.chunk_count ?? 0,
    has_summary: raw.has_summary ?? false,
    summary: raw.summary ?? null,
    children: (raw.children ?? []).map((c) => normalizeNode(c, childLevel + 1)),
  }
}

/** 把后端返回的章节列表归一化为前端章节树（兼容 id / section_id 两种主键） */
export function normalizeChapterTree(raw: RawChapter[] | null | undefined): ChapterNode[] {
  return (raw ?? []).map((node) => normalizeNode(node, 1))
}

export function chapterId(node: ChapterNode): string {
  return node.section_id
}

/**
 * 默认展开一级：顶层节点展开，其下子节点折叠。
 * 返回默认展开节点主键集合。
 */
export function defaultExpandedIds(nodes: ChapterNode[]): Set<string> {
  return new Set(nodes.map(chapterId))
}

export interface FlatChapter {
  node: ChapterNode
  depth: number
  expanded: boolean
  childCount: number
}

/** 按折叠状态把树拍平成渲染行；折叠分支的子节点不进入结果 */
export function flattenTree(
  nodes: ChapterNode[],
  collapsed: Set<string>,
): FlatChapter[] {
  const out: FlatChapter[] = []
  const walk = (list: ChapterNode[], depth: number) => {
    for (const node of list) {
      const expanded = !collapsed.has(chapterId(node))
      out.push({ node, depth, expanded, childCount: node.children.length })
      if (expanded) walk(node.children, depth + 1)
    }
  }
  walk(nodes, 0)
  return out
}

/** 在树中按主键查找章节节点（深度优先） */
export function findChapter(
  nodes: ChapterNode[],
  id: string,
): ChapterNode | null {
  for (const node of nodes) {
    if (chapterId(node) === id) return node
    const hit = findChapter(node.children, id)
    if (hit) return hit
  }
  return null
}

/** 摘要默认折叠时的字符阈值：超过该长度才提供「展开 / 收起」 */
export const SUMMARY_TOGGLE_CHARS = 120

/**
 * 摘要是否超出折叠阈值（需要展开 / 收起按钮）。
 * 空值、非字符串或阈值非法时一律返回 false，避免误渲染按钮。
 */
export function summaryNeedsToggle(
  text: string | null | undefined,
  maxChars: number = SUMMARY_TOGGLE_CHARS,
): boolean {
  if (text == null) return false
  if (typeof text !== 'string') return false
  if (!Number.isFinite(maxChars) || maxChars <= 0) return false
  return text.length > maxChars
}

/**
 * 章节行的页码标签：
 * - 起止页都有 → `p.12–15`；仅有起始页 → `p.12`；都缺 → `—`。
 */
export function chapterPageLabel(
  pageStart: number | null | undefined,
  pageEnd: number | null | undefined,
): string {
  const start = pageStart ?? null
  const end = pageEnd ?? null
  if (start == null) return '—'
  if (end == null || end === start) return `p.${start}`
  return `p.${start}–${end}`
}
