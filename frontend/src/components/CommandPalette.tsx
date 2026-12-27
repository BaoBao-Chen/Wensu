import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import { useNavigate } from 'react-router-dom'
import { useQuickSearch } from '@/api/queries'
import type { QuickSearchItem } from '@/api/types'

/**
 * ⌘K / Ctrl+K 命令面板
 *
 * 数据来自 ``GET /api/search/quick``：页内导航 + 文档 + 会话。
 * 交互与可访问性：基于 Radix Dialog 提供焦点圈定、Esc 关闭、焦点归还触发点；
 * 已有导出等模态弹窗打开时不允许 Ctrl+K 叠开命令面板，避免多层 Esc 错乱。
 */
const KIND_LABEL: Record<QuickSearchItem['type'], string> = {
  page: '页面',
  document: '文档',
  conversation: '会话',
}

function isBlockingModalOpen(): boolean {
  // Radix 的 Dialog.Content 仅在打开时挂载到 DOM；命令面板自身关闭后同样卸载
  return Boolean(
    document.querySelector('.modal[role="dialog"][data-state="open"], [data-modal-exclusive="open"]'),
  )
}

export function CommandPalette() {
  const [open, setOpen] = useState(false)
  const [keyword, setKeyword] = useState('')
  const [cursor, setCursor] = useState(0)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const prevFocusRef = useRef<HTMLElement | null>(null)
  const navigate = useNavigate()
  const { data, isFetching } = useQuickSearch(open ? keyword : '', open)

  const items = useMemo(() => data?.items ?? [], [data])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        // 已有模态弹窗打开时禁止叠开命令面板（避免 z-index 叠层与 Esc 焦点错乱）
        if (!open && isBlockingModalOpen()) {
          e.preventDefault()
          return
        }
        e.preventDefault()
        setOpen((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  useEffect(() => {
    if (open) {
      prevFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
      setKeyword('')
      setCursor(0)
    }
  }, [open])

  useEffect(() => {
    setCursor(0)
  }, [keyword])

  const go = useCallback(
    (item: QuickSearchItem | undefined) => {
      if (!item) return
      setOpen(false)
      if (item.type === 'page') navigate(item.id)
      else if (item.type === 'conversation') navigate(`/chat/${item.id}`)
      else navigate(`/library?doc=${item.id}`)
    },
    [navigate],
  )

  const onInputKeyDown = (e: React.KeyboardEvent) => {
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
    <Dialog.Root open={open} onOpenChange={setOpen} modal>
      <Dialog.Portal>
        <Dialog.Overlay className="cmd-backdrop" style={{ background: 'rgba(16, 44, 43, 0.35)', backdropFilter: 'blur(2px)' }} />
        <Dialog.Content
          className="cmd-panel"
          aria-modal="true"
          aria-describedby={undefined}
          onOpenAutoFocus={(e) => {
            e.preventDefault()
            inputRef.current?.focus()
          }}
          onCloseAutoFocus={(e) => {
            const prev = prevFocusRef.current
            if (prev && prev.isConnected) {
              e.preventDefault()
              prev.focus()
            }
          }}
          style={{
            position: 'fixed',
            top: '12vh',
            left: '50%',
            transform: 'translateX(-50%)',
            zIndex: 151,
            outline: 'none',
          }}
        >
          <Dialog.Title asChild>
            <h2 style={{ position: 'absolute', width: 1, height: 1, overflow: 'hidden', clip: 'rect(0 0 0 0)', margin: -1, padding: 0, border: 0 }}>
              全局搜索与快捷跳转
            </h2>
          </Dialog.Title>
          <input
            ref={inputRef}
            className="cmd-input"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            onKeyDown={onInputKeyDown}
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
                  <span className="cmd-main">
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
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
