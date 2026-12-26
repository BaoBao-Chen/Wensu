import { useEffect, useRef, useState, type ReactNode } from 'react'

/**
 * 两步确认按钮（删除类不可逆操作）。
 * 第一次点击进入"武装"态（默认 4 秒后自动撤销），第二次点击才真正执行。
 * 用于：删除文档、批量删除会话、删除会话。
 */
interface ConfirmButtonProps {
  onConfirm: () => void
  label: ReactNode
  /** 武装态文案 */
  confirmLabel?: string
  className?: string
  title?: string
  disabled?: boolean
  /** 武装有效期（ms） */
  ttl?: number
}

export function ConfirmButton({
  onConfirm,
  label,
  confirmLabel = '确认删除',
  className = '',
  title,
  disabled,
  ttl = 4000,
}: ConfirmButtonProps) {
  const [armed, setArmed] = useState(false)
  const timer = useRef<number | null>(null)

  useEffect(() => {
    return () => {
      if (timer.current) window.clearTimeout(timer.current)
    }
  }, [])

  const click = () => {
    if (!armed) {
      setArmed(true)
      timer.current = window.setTimeout(() => setArmed(false), ttl)
      return
    }
    if (timer.current) window.clearTimeout(timer.current)
    setArmed(false)
    onConfirm()
  }

  return (
    <button
      type="button"
      className={`${className} ${armed ? 'armed' : ''}`.trim()}
      onClick={click}
      title={armed ? '再点一次即执行，4 秒后自动取消' : title}
      disabled={disabled}
    >
      {armed ? confirmLabel : label}
    </button>
  )
}