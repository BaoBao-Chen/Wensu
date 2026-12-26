import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuickSearch } from '@/api/queries'
import type { QuickSearchItem } from '@/api/types'

/**
 * ⌘K / Ctrl+K 命令面板（G-02 补回真实能力）
 *
 * 数据来自 ``GET /api/search/quick``：页内导航 + 文档（doc_name/filename 命中）
 * + 会话（title 命中）。键盘 ↑↓ 选择、Enter 打开、Esc 关闭。
 */
const KIND_LABEL: Record<QuickSearchItem['type'], string> = {
  page: '页面',
  document: '文档',
  conversation: '会话',
}

export function CommandPalette() {
  const [open, setOpen] = useState(false)
  const [keyword, setKeyword] = useState('')
  const [cursor, setCursor] = useState(0)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const navigate = useNavigate()
  const { data, isFetching } = useQuickSearch(open ? keyword : '', open)

  const items = useMemo(() => data?.items ?? [], [data])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setOpen((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  useEffect(() => {
    if (open) {
      setKeyword('')
      setCursor(0)
      window.setTimeout(() => inputRef.current?.focus(), 10)
    }
  }, [open])

  useEffect(() => {
    setCursor(0)
  }, [keyword])

  if (!open) return null

  const go = (item: QuickSearchItem | undefined) => {
    if (!item) return
    setOpen(false)
    if (item.type === 'page') navigate(item.id)
    else if (item.type === 'conversation') navigate(`/chat/${item.id}`)
    else navigate(`/library?doc=${item.id}`)
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      setOpen(false)
      return
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setCursor((c) => Math.min(c + 1, Math.max(items.length - 1, 0)))
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      setCursor((c) => Math.max(c - 1, 0))
      return
    }
    if (e.key === 'Enter') {
      e.preventDefault()
      go(items[cursor])
    }
  }

  return (
    <div className="cmd-backdrop" onMouseDown={() => setOpen(false)}>
      <div className="cmd-panel" onMouseDown={(e) => e.stopPropagation()}>
        <input
          ref={inputRef}
          className="cmd-input"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="搜索文档名、会话标题，或跳到某个页面…"
        />
        <div className="cmd-list">
          {items.length === 0 ? (
            <div className="cmd-group">{isFetching ? '搜索中…' : '没有匹配的结果'}</div>
          ) : (
            items.map((item, i) => (
              <button
                key={`${item.type}-${item.id}`}
                type="button"
                className={`cmd-item${i === cursor ? ' active' : ''}`}
                onMouseEnter={() => setCursor(i)}
                onClick={() => go(item)}
              >
                <span className="kind">{KIND_LABEL[item.type]}</span>
                <span>
                  <span className="t">{item.title}</span>
                  <span className="s" style={{ display: 'block' }}>{item.subtitle}</span>
                </span>
              </button>
            ))
          )}
        </div>
        <div className="cmd-foot">
          <span><kbd>↑</kbd><kbd>↓</kbd>选择</span>
          <span><kbd>Enter</kbd>打开</span>
          <span><kbd>Esc</kbd>关闭</span>
        </div>
      </div>
    </div>
  )
}