/**
 * 文档库摘要展示组件（纯展示，不含业务逻辑）。
 * - 有摘要文本：默认按行数折叠（line-clamp），超出阈值才渲染「展开全文 / 收起」；
 * - 无文本：渲染占位提示（placeholder）。
 * 折叠判定走纯函数 summaryNeedsToggle（见 lib/chapters.ts，带单测）。
 */
import { useEffect, useState } from 'react'
import { summaryNeedsToggle } from '@/lib/chapters'

interface SummaryTextProps {
  /** 摘要原文；null / undefined / 空串视为无摘要 */
  text: string | null | undefined
  /** 无摘要时的占位文案 */
  placeholder?: string
  /** 折叠时保留的行数（CSS line-clamp），默认 3 */
  lineClamp?: number
  className?: string
}

export function SummaryText({
  text,
  placeholder,
  lineClamp = 3,
  className,
}: SummaryTextProps) {
  const [expanded, setExpanded] = useState(false)
  const toggleable = summaryNeedsToggle(text)

  // 切换章节 / 文档后摘要文本变化，回到折叠态，避免沿用旧的展开状态
  useEffect(() => setExpanded(false), [text])

  if (!text) {
    return <p className={`sum-placeholder ${className ?? ''}`}>{placeholder}</p>
  }

  const clamped = !expanded && toggleable

  return (
    <div className={`summary-text ${className ?? ''}`}>
      <p
        className={clamped ? 'summary-clamp' : undefined}
        style={clamped ? { WebkitLineClamp: lineClamp } : undefined}
      >
        {text}
      </p>
      {toggleable && (
        <button
          type="button"
          className="summary-toggle"
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? '收起' : '展开全文'}
        </button>
      )}
    </div>
  )
}
