/**
 * 统计数值渲染（G-04）：加载中显示骨架条，加载完显示数字，
 * 接口失败且无值时才显示「—」，避免首帧闪一个假的「—」。
 */
interface StatValueProps {
  value: number | string | null | undefined
  loading?: boolean
  /** 数字后缀，如 "篇" */
  suffix?: string
  /** 空值兜底文案 */
  placeholder?: string
}

export function StatValue({ value, loading, suffix = '', placeholder = '—' }: StatValueProps) {
  if (loading) return <span className="skel-pulse skel-text" aria-label="加载中" />
  if (value === null || value === undefined || value === '') {
    return <span className="stat-empty">{placeholder}</span>
  }
  return (
    <span>
      {value}
      {suffix}
    </span>
  )
}