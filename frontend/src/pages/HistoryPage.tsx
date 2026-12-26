import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import * as Popover from '@radix-ui/react-popover'
import {
  Check,
  Download,
  File,
  Pencil,
  Pin,
  PinOff,
  Search,
  Trash2,
  X,
} from 'lucide-react'
import { useDocuments } from '@/api/queries'
import {
  downloadConversationMarkdown,
  downloadConversationsZip,
  useBatchConversations,
  useDeleteConversation,
  useHistoryConversations,
  useRenameConversation,
  useSetPinned,
} from '@/api/historyApi'
import { groupConversations } from '@/lib/conversations'
import { formatRelativeTime } from '@/lib/utils'
import { useUiStore } from '@/store/uiStore'
import { toast } from '@/store/toastStore'
import { EmptyState } from '@/components/ui/EmptyState'
import type {
  ConversationExportRequest,
  ConversationSummary,
} from '@/api/types'
import '@/styles/history.css'

type TimeFilter = 'all' | 'today' | 'week' | 'earlier'

const TIME_CHIPS: Array<{ id: TimeFilter; label: string }> = [
  { id: 'all', label: '全部时间' },
  { id: 'today', label: '今天' },
  { id: 'week', label: '近 7 天' },
  { id: 'earlier', label: '更早' },
]

const DAY_MS = 24 * 60 * 60 * 1000

/** 时间筛选 → 后端 updated_at 区间（本地零点转 UTC ISO8601 再比较） */
function timeRange(filter: TimeFilter): { from?: string; to?: string } {
  const now = new Date()
  if (filter === 'today') {
    const midnight = new Date(now)
    midnight.setHours(0, 0, 0, 0)
    return { from: midnight.toISOString() }
  }
  if (filter === 'week') {
    return { from: new Date(now.getTime() - 7 * DAY_MS).toISOString() }
  }
  if (filter === 'earlier') {
    return { to: new Date(now.getTime() - 7 * DAY_MS).toISOString() }
  }
  return {}
}

function badgeClass(badge: string): string {
  if (badge.includes('拒答')) return 'pill red'
  if (badge.includes('无依据') || badge.includes('矛盾')) return 'pill orange'
  if (badge.includes('已对比')) return 'pill jade'
  return 'pill gray'
}

interface ArmButtonProps {
  onConfirm: () => void
  label: ReactNode
  confirmLabel: ReactNode
  className?: string
  title?: string
  disabled?: boolean
  ttl?: number
}

/** 两步武装按钮（删除类不可逆操作）：首点武装，4 秒内再点才执行；武装态自动撤销 */
function ArmButton({ onConfirm, label, confirmLabel, className = '', title, disabled, ttl = 4000 }: ArmButtonProps) {
  const [armed, setArmed] = useState(false)
  const timer = useRef<number | null>(null)

  useEffect(() => () => {
    if (timer.current) window.clearTimeout(timer.current)
  }, [])

  const click = (e: React.MouseEvent) => {
    e.stopPropagation()
    if (disabled) return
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
      className={`${className}${armed ? ' armed' : ''}`.trim()}
      onClick={click}
      title={armed ? '再点一次即执行，4 秒后自动取消' : title}
      disabled={disabled}
    >
      {armed ? confirmLabel : label}
    </button>
  )
}

/** 会话打包导出请求体（勾选优先，未勾选走全部） */
function zipPayload(ids: string[]): ConversationExportRequest {
  return {
    scope: ids.length ? 'selected' : 'all',
    conversation_ids: ids,
    format: 'markdown',
    include: { citations: true, retrieval: true, verification: true, metadata: true },
    filter: { from: null, to: null, query: null },
  }
}

interface RowCallbacks {
  batchMode: boolean
  selected: Set<string>
  renameId: string | null
  renameValue: string
  onToggleSelect: (id: string) => void
  onOpen: (id: string) => void
  onStartRename: (conv: ConversationSummary) => void
  onCommitRename: () => void
  onCancelRename: () => void
  onRenameValue: (v: string) => void
  onTogglePin: (conv: ConversationSummary) => void
  onExport: (conv: ConversationSummary) => void
  onDelete: (conv: ConversationSummary) => void
}

function ConversationRow({ conv, cb }: { conv: ConversationSummary; cb: RowCallbacks }) {
  const id = conv.conversation_id
  const isSelected = cb.selected.has(id)
  const renaming = cb.renameId === id

  const handleRowClick = () => {
    if (cb.batchMode) {
      cb.onToggleSelect(id)
    } else {
      cb.onOpen(id)
    }
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    const tag = (e.target as HTMLElement)?.tagName
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'BUTTON') return
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      handleRowClick()
    }
  }

  return (
    <div
      className={`hrow${isSelected ? ' sel' : ''}${cb.batchMode ? ' batch' : ''}`}
      onClick={handleRowClick}
      onKeyDown={onKeyDown}
      role="link"
      tabIndex={0}
      aria-label={conv.title || conv.first_question || '未命名会话'}
    >
      {cb.batchMode && (
        <span
          className={`cbx${isSelected ? ' on' : ''}`}
          onClick={(e) => {
            e.stopPropagation()
            cb.onToggleSelect(id)
          }}
        >
          {isSelected && <Check size={11} />}
        </span>
      )}

      <div className="hrow-main">
        <div className="hrow-t">
          {conv.pinned && <Pin size={13} className="pin" />}
          {renaming ? (
            <input
              className="rename-input"
              autoFocus
              value={cb.renameValue}
              onChange={(e) => cb.onRenameValue(e.target.value)}
              onClick={(e) => e.stopPropagation()}
              onKeyDown={(e) => {
                e.stopPropagation()
                if (e.key === 'Enter') cb.onCommitRename()
                if (e.key === 'Escape') cb.onCancelRename()
              }}
              onBlur={cb.onCommitRename}
              maxLength={80}
            />
          ) : (
            <span className="hrow-title">{conv.title || conv.first_question || '未命名会话'}</span>
          )}
          {conv.badges.map((b) => (
            <span key={b} className={badgeClass(b)}>
              {b}
            </span>
          ))}
        </div>
        <div className="hrow-meta">
          {conv.doc_names.map((d) => (
            <span key={d} className="dchip">
              <File size={11} />
              {d}
            </span>
          ))}
          <span className="meta-counts">
            {conv.message_count != null ? `${conv.message_count} 条消息` : '—'}
            <span className="dot">·</span>
            {conv.citation_count != null ? `${conv.citation_count} 段引用` : '—'}
          </span>
        </div>
      </div>

      <div className="hrow-side">
        <span className="hrow-time">{formatRelativeTime(conv.updated_at)}</span>
        {!cb.batchMode && (
          <div className="hrow-act">
            <button
              type="button"
              className="icon-btn"
              title="导出 Markdown"
              onClick={(e) => {
                e.stopPropagation()
                cb.onExport(conv)
              }}
            >
              <Download size={14} />
            </button>
            <button
              type="button"
              className="icon-btn"
              title="重命名"
              onClick={(e) => {
                e.stopPropagation()
                cb.onStartRename(conv)
              }}
            >
              <Pencil size={14} />
            </button>
            <button
              type="button"
              className="icon-btn"
              title={conv.pinned ? '取消置顶' : '置顶'}
              onClick={(e) => {
                e.stopPropagation()
                cb.onTogglePin(conv)
              }}
            >
              {conv.pinned ? <PinOff size={14} /> : <Pin size={14} />}
            </button>
            <ArmButton
              className="icon-btn del"
              title="删除"
              label={<Trash2 size={14} />}
              confirmLabel="确认删除"
              onConfirm={() => cb.onDelete(conv)}
            />
          </div>
        )}
      </div>
    </div>
  )
}

export function HistoryPage() {
  const navigate = useNavigate()
  const setExportPrefill = useUiStore((s) => s.setExportPrefill)
  const exportOpen = useUiStore((s) => s.exportOpen)
  const setExportOpen = useUiStore((s) => s.setExportOpen)

  const [keyword, setKeyword] = useState('')
  const [timeFilter, setTimeFilter] = useState<TimeFilter>('all')
  const [docId, setDocId] = useState<string | null>(null)
  const [batchMode, setBatchMode] = useState(false)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [renameId, setRenameId] = useState<string | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [docsOpen, setDocsOpen] = useState(false)

  const range = useMemo(() => timeRange(timeFilter), [timeFilter])
  const { data, isLoading, isError } = useHistoryConversations({
    query: keyword.trim() || undefined,
    from: range.from,
    to: range.to,
    docId: docId ?? undefined,
  })
  const items = data?.items ?? []
  const total = data?.total ?? items.length
  const groups = useMemo(() => groupConversations(items, new Date()), [items])

  const { data: docsData } = useDocuments({ pageSize: 100 })
  const docs = docsData?.items ?? []
  const selectedDoc = docs.find((d) => d.doc_id === docId) ?? null

  // 关闭导出弹窗后清空预填
  useEffect(() => {
    if (!exportOpen) setExportPrefill(null)
  }, [exportOpen, setExportPrefill])

  const renameMut = useRenameConversation()
  const pinMut = useSetPinned()
  const deleteMut = useDeleteConversation()
  const batchMut = useBatchConversations()

  const toggleSelect = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const exitBatch = () => {
    setBatchMode(false)
    setSelected(new Set())
  }

  const openConversation = (id: string) => navigate(`/chat/${id}`)

  const startRename = (conv: ConversationSummary) => {
    setRenameId(conv.conversation_id)
    setRenameValue(conv.title || conv.first_question)
  }
  const commitRename = () => {
    if (!renameId) return
    const value = renameValue.trim()
    if (!value) {
      setRenameId(null)
      return
    }
    renameMut.mutate(
      { id: renameId, title: value },
      {
        onSuccess: () => toast('已重命名'),
        onError: (err) => toast(err.message, 'error'),
      },
    )
    setRenameId(null)
  }
  const cancelRename = () => setRenameId(null)

  const togglePin = (conv: ConversationSummary) => {
    pinMut.mutate(
      { id: conv.conversation_id, pinned: !conv.pinned },
      {
        onSuccess: () => toast(conv.pinned ? '已取消置顶' : '已置顶'),
        onError: (err) => toast(err.message, 'error'),
      },
    )
  }

  const exportOne = (conv: ConversationSummary) => {
    downloadConversationMarkdown(conv.conversation_id)
      .then(() => toast('已导出 Markdown'))
      .catch((err: Error) => toast(err.message, 'error'))
  }

  const deleteOne = (conv: ConversationSummary) => {
    deleteMut.mutate(
      { id: conv.conversation_id },
      {
        onSuccess: () => {
          toast('会话已删除')
          setSelected((prev) => {
            const next = new Set(prev)
            next.delete(conv.conversation_id)
            return next
          })
        },
        onError: (err) => toast(err.message, 'error'),
      },
    )
  }

  const batchPin = () => {
    const ids = Array.from(selected)
    if (!ids.length) return
    batchMut.mutate(
      { action: 'pin', ids },
      {
        onSuccess: (res) => {
          toast(`已置顶 ${res.affected} 条`)
          exitBatch()
        },
        onError: (err) => toast(err.message, 'error'),
      },
    )
  }

  const batchDelete = () => {
    const ids = Array.from(selected)
    if (!ids.length) return
    batchMut.mutate(
      { action: 'delete', ids },
      {
        onSuccess: (res) => {
          toast(`已删除 ${res.affected} 条`)
          exitBatch()
        },
        onError: (err) => toast(err.message, 'error'),
      },
    )
  }

  const batchExport = () => {
    const ids = Array.from(selected)
    downloadConversationsZip(zipPayload(ids))
      .then(() => toast('会话打包已开始下载'))
      .catch((err: Error) => toast(err.message, 'error'))
  }

  const openExportDialog = () => {
    const ids = Array.from(selected)
    setExportPrefill(ids.length ? { scope: 'selected', ids } : { scope: 'all', ids: [] })
    setExportOpen(true)
  }

  const cb: RowCallbacks = {
    batchMode,
    selected,
    renameId,
    renameValue,
    onToggleSelect: toggleSelect,
    onOpen: openConversation,
    onStartRename: startRename,
    onCommitRename: commitRename,
    onCancelRename: cancelRename,
    onRenameValue: setRenameValue,
    onTogglePin: togglePin,
    onExport: exportOne,
    onDelete: deleteOne,
  }

  return (
    <section className="view history-page">
      <div className="page-head">
        <div>
          <span className="eyebrow">History · 可回溯的问答</span>
          <h1 className="page-title">问答历史</h1>
          <p className="page-sub">
            {total} 条会话 · 全部保留引用关系，支持检索、置顶、批量导出（格式兼容 DeepSeek 网页版）。
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button className="btn primary" onClick={openExportDialog}>
            <Download size={16} />
            导出记录
          </button>
        </div>
      </div>

      <div className="hist-toolbar">
        <div className="search" style={{ flex: '0 0 280px' }}>
          <Search size={15} />
          <input
            placeholder="搜索提问内容、文档名或答案关键词"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>
        {TIME_CHIPS.map((chip) => (
          <button
            key={chip.id}
            className={`chip-filter${timeFilter === chip.id ? ' on' : ''}`}
            onClick={() => setTimeFilter(chip.id)}
          >
            {chip.label}
          </button>
        ))}
        <span className="toolbar-divider" />

        <Popover.Root open={docsOpen} onOpenChange={setDocsOpen}>
          <Popover.Trigger asChild>
            <button className={`chip-filter${docId ? ' on' : ''}`}>
              <File size={13} />
              {selectedDoc ? selectedDoc.doc_name : '按文档筛选'}
            </button>
          </Popover.Trigger>
          <Popover.Portal>
            <Popover.Content className="doc-popover" align="start" sideOffset={8}>
              <div className="doc-popover-head">
                <span>选择引用过的文档</span>
                {docId && (
                  <button
                    className="doc-popover-clear"
                    onClick={() => {
                      setDocId(null)
                      setDocsOpen(false)
                    }}
                  >
                    <X size={12} />
                    清除
                  </button>
                )}
              </div>
              <div className="doc-popover-list">
                {docs.length === 0 && <div className="doc-popover-empty">暂无可选文档</div>}
                {docs.map((d) => (
                  <button
                    key={d.doc_id}
                    className={`doc-popover-item${docId === d.doc_id ? ' on' : ''}`}
                    onClick={() => {
                      setDocId(d.doc_id === docId ? null : d.doc_id)
                      setDocsOpen(false)
                    }}
                  >
                    <span className="doc-popover-name">{d.doc_name}</span>
                    {docId === d.doc_id && <Check size={13} />}
                  </button>
                ))}
              </div>
            </Popover.Content>
          </Popover.Portal>
        </Popover.Root>

        <div className="toolbar-right">
          <span className="count-total">共 {total} 条</span>
          <button
            className={`btn sm${batchMode ? ' ghost' : ''}`}
            onClick={() => (batchMode ? exitBatch() : setBatchMode(true))}
          >
            {batchMode ? '退出批量' : '批量选择'}
          </button>
        </div>
      </div>

      {batchMode && (
        <div className="selbar">
          <span>
            已选择 <span className="n">{selected.size}</span> 条会话
          </span>
          <span className="sp" />
          <button className="selbar-btn" onClick={batchExport} disabled={!selected.size}>
            <Download size={13} />
            导出所选
          </button>
          <button className="selbar-btn" onClick={batchPin} disabled={!selected.size}>
            <Pin size={13} />
            置顶
          </button>
          <ArmButton
            className="selbar-btn"
            label="删除"
            confirmLabel="确认删除"
            disabled={!selected.size}
            onConfirm={batchDelete}
          />
          <button className="selbar-btn" onClick={exitBatch}>
            取消
          </button>
        </div>
      )}

      {isError && (
        <EmptyState title="会话列表加载失败" hint="网络或服务异常，稍后重试。" />
      )}
      {!isError && isLoading && <div className="hist-loading">正在加载会话…</div>}
      {!isError && !isLoading && items.length === 0 && (
        <EmptyState
          title="还没有历史会话"
          hint={keyword || docId || timeFilter !== 'all' ? '当前筛选条件下没有匹配的会话。' : '去首页提第一个问题吧。'}
        />
      )}

      {!isError && !isLoading && items.length > 0 && (
        <div className="hist-list">
          {groups.map(
            (group) =>
              group.items.length > 0 && (
                <div key={group.key}>
                  <div className="group-label">
                    {group.label} <span className="c">{group.items.length}</span>
                  </div>
                  {group.items.map((conv) => (
                    <ConversationRow key={conv.conversation_id} conv={conv} cb={cb} />
                  ))}
                </div>
              ),
          )}
        </div>
      )}
    </section>
  )
}
