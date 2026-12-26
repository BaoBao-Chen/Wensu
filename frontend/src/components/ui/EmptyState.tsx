import type { ReactNode } from 'react'

/** 统一空态：图标 + 一句主文案 + 可选副文案/操作 */
interface EmptyStateProps {
  title: string
  hint?: string
  action?: ReactNode
  /** 紧凑模式（嵌在卡片/右栏里） */
  compact?: boolean
}

export function EmptyState({ title, hint, action, compact }: EmptyStateProps) {
  return (
    <div className={`empty-state${compact ? ' compact' : ''}`}>
      <div className="empty-title">{title}</div>
      {hint ? <div className="empty-hint">{hint}</div> : null}
      {action ? <div className="empty-action">{action}</div> : null}
    </div>
  )
}