/**
 * 历史页 / 对比页修复配套纯函数（M-025 / M-026 / M-059 / M-062）
 *
 * 全部为无副作用纯函数，供页面组件与 vitest 单测共同引用。
 */

/**
 * 批量选择只消费「当前可见且被勾选」的 id 交集（M-026）。
 * 跨筛选 / 翻页后隐藏的勾选 id 不进入置顶、删除、打包导出请求。
 */
export function visibleSelectedIds(
  selected: Iterable<string>,
  visibleIds: ReadonlySet<string>,
): string[] {
  const out: string[] = []
  for (const id of selected) {
    if (visibleIds.has(id)) out.push(id)
  }
  return out
}

/** 页码越界钳制：最小 1，最大 totalPages（totalPages 至少为 1） */
export function clampPage(page: number, totalPages: number): number {
  const max = Math.max(1, totalPages)
  if (Number.isNaN(page)) return 1
  return Math.min(max, Math.max(1, Math.floor(page)))
}

/**
 * 重命名是否「无实际变化」（M-059）：
 * trim 后标题与原标题完全相同则视为未修改，不发 PATCH、不弹成功 toast。
 * 空标题分支由调用方单独处理。
 */
export function renameUnchanged(nextTitle: string, currentTitle: string): boolean {
  return nextTitle.trim() === currentTitle.trim()
}

/**
 * 已选文档中标题重复的名称清单（M-062）。
 * 同名不同 doc_id 可能是同一文件重复入库，用于在选择区给出非阻断提示。
 */
export function duplicateSelectedNames(
  selectedIds: string[],
  docs: ReadonlyArray<{ doc_id: string; doc_name: string }>,
): string[] {
  const byId = new Map(docs.map((d) => [d.doc_id, d.doc_name]))
  const counts = new Map<string, number>()
  for (const id of selectedIds) {
    const name = byId.get(id)
    if (!name) continue
    counts.set(name, (counts.get(name) ?? 0) + 1)
  }
  return [...counts.entries()].filter(([, n]) => n > 1).map(([name]) => name)
}

/** 同名文档的短尾号标识：取 doc_id 后 6 位，保证两篇同名 PDF 肉眼可区分 */
export function docIdTail(docId: string): string {
  return docId.slice(-6)
}
