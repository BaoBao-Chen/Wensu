/**
 * 渐进披露文本块：默认按行数 clamp，溢出时显示「展开/收起」。
 * 用于对比单元格、差异卡、证据片段、结论等长文本的人性化分层展示。
 */
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'

interface ClampTextProps {
  children: ReactNode
  /** 折叠时最大行数 */
  lines?: number
  className?: string
  /** 展开按钮文案 */
  expandLabel?: string
  collapseLabel?: string
}

export function ClampText({
  children,
  lines = 3,
  className = '',
  expandLabel = '展开全文',
  collapseLabel = '收起',
}: ClampTextProps) {
  const ref = useRef<HTMLDivElement>(null)
  const [overflow, setOverflow] = useState(false)
  const [open, setOpen] = useState(false)

  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => {
      // 折叠态下 scrollHeight > clientHeight 即溢出
      const clamped = el.scrollHeight > el.clientHeight + 2
      setOverflow(clamped)
    }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [children, lines])

  return (
    <div className={`clamp-wrap ${className}`}>
      <div
        ref={ref}
        className="clamp-body"
        style={
          open
            ? undefined
            : {
                display: '-webkit-box',
                WebkitLineClamp: lines,
                WebkitBoxOrient: 'vertical',
                overflow: 'hidden',
              }
        }
      >
        {children}
      </div>
      {(overflow || open) && (
        <button
          type="button"
          className="clamp-toggle"
          aria-expanded={open}
          onClick={(e) => {
            e.stopPropagation()
            setOpen((v) => !v)
          }}
        >
          {open ? collapseLabel : expandLabel}
        </button>
      )}
    </div>
  )
}

export default ClampText