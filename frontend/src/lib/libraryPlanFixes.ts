import type { DocStatus } from '@/api/types'

/** URL ?page= 允许的上限值，超出即视为非法 */
export const MAX_PAGE_VALUE = 1_000_000

/**
 * 解析 URL `?page=` 参数。
 * 仅接受有限正整数（`1` ~ `MAX_PAGE_VALUE`）；
 * `abc` / `-1` / `1.5` / 空串 / 超上限 等一律返回 `null`，由调用方回落第 1 页并清洗 URL。
 */
export function parsePageParam(raw: string | null | undefined): number | null {
  if (raw == null) return null
  const trimmed = raw.trim()
  if (!/^\d+$/.test(trimmed)) return null
  const n = Number(trimmed)
  if (!Number.isSafeInteger(n) || n < 1 || n > MAX_PAGE_VALUE) return null
  return n
}

/** 基于 total 计算最大页数；total 缺失 / 非正数时至少 1 页 */
export function totalPagesFor(total: number | null | undefined, pageSize: number): number {
  if (total == null || !Number.isFinite(total) || total <= 0) return 1
  if (!Number.isFinite(pageSize) || pageSize <= 0) return 1
  return Math.max(1, Math.ceil(total / pageSize))
}

/** 把当前页码钳制到合法区间 [1, totalPages]；非法/越界页码回落，不回退到 0 */
export function clampPage(page: number, total: number | null | undefined, pageSize: number): number {
  const tp = totalPagesFor(total, pageSize)
  if (!Number.isFinite(page) || page < 1) return 1
  return Math.min(tp, Math.floor(page))
}

/**
 * 判断文档是否 PDF：`file_type === 'pdf'` 或文件名（filename/doc_name）后缀为 `.pdf` 即视为可内联预览。
 * 其余类型（docx / md / html / htm …）前端不内联打开，强制走下载链路，避免 HTML 原件在本站源内执行脚本。
 */
export function isPdfDoc(
  fileType: string | null | undefined,
  filename: string,
  docName: string,
): boolean {
  const extOf = (name: string) => {
    const lower = (name ?? '').toLowerCase()
    const idx = lower.lastIndexOf('.')
    return idx >= 0 ? lower.slice(idx + 1) : ''
  }
  if ((fileType ?? '').toLowerCase() === 'pdf') return true
  return extOf(filename) === 'pdf' || extOf(docName) === 'pdf'
}

/** 排序方向归一化：非 `asc` 一律回退默认 `desc` */
export function normalizeOrder(raw: string | null | undefined): 'asc' | 'desc' {
  return raw === 'asc' ? 'asc' : 'desc'
}

/** 分段状态 → SEGS 索引；未命中（未知状态 / 空）返回 0（全部） */
export function segIndexForStatus(
  status: DocStatus | undefined,
  statuses: (DocStatus | undefined)[],
): number {
  const idx = statuses.findIndex((s) => s === status)
  return idx >= 0 ? idx : 0
}

/** 索引 → 分段状态；越界/非整数回退 0（全部），返回 undefined */
export function statusForSegIndex(
  index: number,
  statuses: (DocStatus | undefined)[],
): DocStatus | undefined {
  if (!Number.isSafeInteger(index) || index < 0 || index >= statuses.length) return undefined
  return statuses[index]
}

export interface LibraryFilterParams {
  keyword: string
  segStatus: DocStatus | undefined
  order: 'asc' | 'desc'
  /** 为 true 时同时把 page 重置为 1（筛选/排序变化场景） */
  resetPage: boolean
}

/**
 * 把文档库筛选条件（keyword / seg / order）写入 URLSearchParams，保留 `?doc=` 等既有参数。
 * - 关键词为空 → 删除 `keyword`；分段为「全部」→ 删除 `seg`；`desc` 为默认 → 不写 `order`。
 * - `resetPage` 为 true 时删除 `page`（等价第 1 页），避免筛选后停在越界页。
 */
export function buildLibrarySearchParams(
  prev: URLSearchParams,
  opts: LibraryFilterParams,
): URLSearchParams {
  const next = new URLSearchParams(prev)
  const kw = opts.keyword.trim()
  if (kw) next.set('keyword', kw)
  else next.delete('keyword')

  if (opts.segStatus == null) next.delete('seg')
  else next.set('seg', opts.segStatus)

  if (opts.order === 'desc') next.delete('order')
  else next.set('order', opts.order)

  if (opts.resetPage) next.delete('page')
  return next
}
