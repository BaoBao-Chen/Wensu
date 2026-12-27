/**
 * 问答 / 溯源域展示用纯函数（不触碰业务逻辑、不读 DOM）。
 */

/** 可从文件名尾部剥离的文档扩展名（不区分大小写） */
const NAME_EXT_RE = /\.(pdf|docx?|md|txt)$/i

/**
 * 去掉文档名尾部的扩展名（.pdf / .docx / .doc / .md / .txt），用于卡片内短名展示。
 * - 空值 / 纯空白返回空串（调用方再兜底「未命名文档」）；
 * - 只剥离最后一段扩展名，中间的点（如 `论文_v2.3.pdf`）保留；
 * - 不做截断省略，省略号由 CSS `text-overflow: ellipsis` 负责。
 */
export function shortDocName(name: string | null | undefined): string {
  if (name == null) return ''
  const trimmed = String(name).trim()
  if (!trimmed) return ''
  return trimmed.replace(NAME_EXT_RE, '')
}

/**
 * 判断一段原文片段是否需要折叠（默认约 3 行内展示，超出给「展开/收起」）。
 * 纯字符长度启发式：卡片宽度随布局变化，DOM 逐行度量成本高，
 * 这里按常见窄卡片每行约 28~30 个 CJK 字符估算，3 行阈值约 90 字。
 * 返回 false 时：片段较短，直接完整展示，不渲染展开按钮。
 */
export function shouldClampSnippet(text: string | null | undefined, maxChars = 90): boolean {
  if (text == null) return false
  const trimmed = String(text).trim()
  if (!trimmed) return false
  return trimmed.length > maxChars
}
