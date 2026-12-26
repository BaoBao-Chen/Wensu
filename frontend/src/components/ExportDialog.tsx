import { useEffect, useMemo, useRef, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import * as Checkbox from '@radix-ui/react-checkbox'
import { Check, Download, FileJson, FileText, ShieldCheck, X } from 'lucide-react'
import { useLocation } from 'react-router-dom'
import { useUiStore } from '@/store/uiStore'
import { requestBlob, saveBlobToFile } from '@/api/http'
import { toast } from '@/store/toastStore'
import {
  fetchConversationPreview,
  type ConversationPreview,
} from '@/api/exportApi'
import { useConversations } from '@/api/queries'
import '@/styles/export.css'

type Format = 'json' | 'markdown' | 'pdf'
type Scope = 'current' | 'selected' | 'all'

const FORMATS: Array<{
  id: Format
  title: string
  desc: string
  icon: React.ReactNode
}> = [
  { id: 'json', title: 'JSON 数据包', desc: '结构化清单与会话消息，含完整思考链', icon: <FileJson size={16} /> },
  { id: 'markdown', title: 'Markdown', desc: '带引用锚点的 .md，适合放进论文附录', icon: <FileText size={16} /> },
  { id: 'pdf', title: 'PDF 报告', desc: '含原文引用片段与页码，可直接打印', icon: <Download size={16} /> },
]

const INCLUDE_ITEMS: Array<{
  key: 'citations' | 'retrieval' | 'verification' | 'metadata'
  label: string
  hint?: string
}> = [
  { key: 'retrieval', label: '思考与检索过程' },
  { key: 'citations', label: '引用原文片段与页码', hint: '推荐' },
  { key: 'verification', label: '答案校验与无依据声明' },
  { key: 'metadata', label: '模型与耗时统计' },
]

/** 文件名扩展名随格式变化（预览树叶子） */
function leafExt(format: Format): string {
  return { json: 'json', markdown: 'md', pdf: 'pdf' }[format]
}

/** 根打包文件后缀：JSON 恒为 zip；单会话 md/pdf 直出，多会话再打 zip */
function archiveExt(format: Format, total: number): string {
  if (format === 'json') return 'zip'
  return total === 1 ? leafExt(format) : 'zip'
}

function shortId(id: string): string {
  const hex = id.replace(/^[a-z]+_/, '')
  return hex.slice(0, 8)
}

function formatSize(kb: number): string {
  if (kb <= 0) return '0 KB'
  if (kb < 1) return `${Math.max(1, Math.round(kb * 1024))} B`
  if (kb >= 1024) return `${(kb / 1024).toFixed(1)} MB`
  return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`
}

function firstAvailableScope(enabled: Record<Scope, boolean>): Scope | null {
  if (enabled.current) return 'current'
  if (enabled.selected) return 'selected'
  if (enabled.all) return 'all'
  return null
}

export function ExportDialog() {
  const location = useLocation()
  const open = useUiStore((s) => s.exportOpen)
  const setOpen = useUiStore((s) => s.setExportOpen)
  const conversationId = useUiStore((s) => s.conversationId)
  const exportPrefill = useUiStore((s) => s.exportPrefill)
  const setExportPrefill = useUiStore((s) => s.setExportPrefill)

  const [format, setFormat] = useState<Format>('json')
  const [scope, setScope] = useState<Scope | null>(null)
  const [include, setInclude] = useState({
    retrieval: true,
    citations: true,
    verification: true,
    metadata: false,
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [previewRes, setPreviewRes] = useState<{ scope: Scope; data: ConversationPreview } | null>(null)
  // 仅使用属于当前 scope 的已返回预览；加载期间为 null（与 currentPreview 一样不把加载中误判为 0 条）
  const preview = previewRes && previewRes.scope === scope ? previewRes.data : null
  const [allPreview, setAllPreview] = useState<ConversationPreview | null>(null)
  const [currentPreviewState, setCurrentPreviewState] = useState<{ id: string; data: ConversationPreview } | null>(null)
  const prevFocusRef = useRef<HTMLElement | null>(null)

  const selectedIds = useMemo(() => exportPrefill?.ids ?? [], [exportPrefill])
  // 「当前会话」仅在问答详情路由且会话在预览中真实非空可用时可选，避免跨页/已删会话残留绑定
  const onChatDetailRoute =
    location.pathname.startsWith('/chat/') && location.pathname !== '/chat/new'
  const currentPreview =
    currentPreviewState && currentPreviewState.id === conversationId ? currentPreviewState.data : null
  const currentEnabled =
    Boolean(conversationId && onChatDetailRoute) &&
    (currentPreview ? currentPreview.total > 0 : true)
  const convListQuery = useConversations({ page: 1, pageSize: 100 })
  const currentTitle = useMemo(() => {
    if (!conversationId) return null
    const hit = convListQuery.data?.items.find((c) => c.conversation_id === conversationId)
    return hit?.title ?? null
  }, [convListQuery.data, conversationId])
  const selectedEnabled =
    selectedIds.length > 0 &&
    !(scope === 'selected' && preview !== null && preview.total === 0)
  const allTotal = allPreview?.total ?? 0
  const allEnabled = allPreview !== null && allTotal > 0

  const enabledMap: Record<Scope, boolean> = {
    current: currentEnabled,
    selected: selectedEnabled,
    all: allEnabled,
  }

  // 打开弹窗时：复位状态，按预填或第一个可用项落初始范围；无可用项则不选中
  useEffect(() => {
    if (!open) return
    prevFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setError(null)
    setBusy(false)
    const enabledNow: Record<Scope, boolean> = {
      current: currentEnabled,
      selected: selectedEnabled,
      all: allEnabled,
    }
    let next: Scope | null = firstAvailableScope(enabledNow)
    if (exportPrefill?.scope && enabledNow[exportPrefill.scope]) {
      next = exportPrefill.scope
    }
    setScope(next)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  // 预览异步返回后：若当前 scope 已失效（如全部为 0 / 会话被删除），回落到第一个可用项或 null
  useEffect(() => {
    if (!open) return
    if (!scope || !enabledMap[scope]) {
      let next = firstAvailableScope(enabledMap)
      if (exportPrefill?.scope && enabledMap[exportPrefill.scope]) next = exportPrefill.scope
      setScope(next)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, currentEnabled, selectedEnabled, allEnabled])

  // 当前会话有效性预览（检测会话是否已被删除/清空）
  useEffect(() => {
    if (!open || !conversationId || !onChatDetailRoute) {
      setCurrentPreviewState(null)
      return
    }
    let cancelled = false
    const targetId = conversationId
    fetchConversationPreview('current', targetId, [])
      .then((res) => {
        if (!cancelled) setCurrentPreviewState({ id: targetId, data: res })
      })
      .catch(() => {
        if (!cancelled) setCurrentPreviewState({ id: targetId, data: { items: [], total: 0, estimated_kb: 0 } })
      })
    return () => {
      cancelled = true
    }
  }, [open, conversationId, onChatDetailRoute])

  // 当前所选范围的真实预览（响应按发起时的 scope 归档，避免慢响应覆盖当前范围预览）
  useEffect(() => {
    if (!open || !scope) return
    const targetScope = scope
    if (!enabledMap[targetScope]) return
    let cancelled = false
    fetchConversationPreview(targetScope, conversationId, selectedIds)
      .then((res) => {
        if (!cancelled) setPreviewRes({ scope: targetScope, data: res })
      })
      .catch(() => {
        if (!cancelled) setPreviewRes({ scope: targetScope, data: { items: [], total: 0, estimated_kb: 0 } })
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, scope, conversationId, selectedIds, currentEnabled, selectedEnabled, allEnabled])

  // 「全部会话」真实规模（不随当前所选范围变化）
  useEffect(() => {
    if (!open) {
      setAllPreview(null)
      return
    }
    let cancelled = false
    fetchConversationPreview('all', conversationId, [])
      .then((res) => {
        if (!cancelled) setAllPreview(res)
      })
      .catch(() => {
        if (!cancelled) setAllPreview({ items: [], total: 0, estimated_kb: 0 })
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const closeDialog = () => {
    setExportPrefill(null)
    setOpen(false)
  }

  const pickScope = (next: Scope) => {
    if (!enabledMap[next]) return
    setScope(next)
  }

  const scopeOptions: Array<{ id: Scope; label: string; hint: string; disabled: boolean }> = [
    {
      id: 'current',
      label: '当前会话',
      hint: currentEnabled
        ? currentTitle
          ? `会话：${currentTitle.slice(0, 16)}`
          : '当前问答会话'
        : !onChatDetailRoute
          ? '需在问答详情页使用'
          : '当前会话已删除或为空',
      disabled: !currentEnabled,
    },
    {
      id: 'selected',
      label: '已勾选会话',
      hint: selectedEnabled ? `${selectedIds.length} 条会话` : '先到历史页勾选',
      disabled: !selectedEnabled,
    },
    {
      id: 'all',
      label: '全部会话',
      hint: allPreview ? `${allTotal} 条会话` : '正在统计…',
      disabled: !allEnabled,
    },
  ]

  const previewItems = preview?.items ?? []
  const visibleItems = previewItems.slice(0, 5)
  const hiddenCount = previewItems.length - visibleItems.length
  const ext = leafExt(format)
  const rootDate = new Date().toISOString().slice(0, 10)
  const effective = scope === 'all' ? (allPreview ?? preview) : preview
  const totalCount = effective?.total ?? 0
  const fileName = `wensu_export_${rootDate}.${archiveExt(format, totalCount)}`

  const exportEnabled =
    Boolean(scope && enabledMap[scope]) &&
    !busy &&
    (effective ? effective.total > 0 : true)

  const exportQuery = useMemo(() => {
    if (!scope || !enabledMap[scope]) return null
    const ids = scope === 'current'
      ? (conversationId ? [conversationId] : [])
      : scope === 'selected'
        ? [...selectedIds]
        : []
    return {
      scope,
      format,
      citations: include.citations,
      retrieval: include.retrieval,
      verification: include.verification,
      metadata: include.metadata,
      ids: ids.length ? ids.join(',') : undefined,
      current_id: scope === 'current' && conversationId ? conversationId : undefined,
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope, conversationId, selectedIds, format, include, currentEnabled, selectedEnabled, allEnabled])

  /**
   * 导出：先真实请求后端并检查 HTTP 状态码，成功拿到文件流后再触发下载；
   * 后端返回 400/500 时留在弹窗展示真实错误原因，绝不弹「已开始下载」假成功。
   */
  const handleExport = async () => {
    if (!scope || !exportEnabled || !exportQuery) {
      const fallback =
        scope === 'current'
          ? '当前会话不可导出：请确认正在问答详情页且会话非空'
          : scope === 'selected'
            ? '请先勾选要导出的会话'
            : '当前范围没有可导出的会话记录'
      setError(fallback)
      return
    }
    setBusy(true)
    setError(null)
    try {
      const { blob, filename } = await requestBlob('/export/conversations/file', {
        method: 'GET',
        query: exportQuery,
      })
      saveBlobToFile(blob, filename || fileName)
      toast('会话文件已开始下载', 'ok')
      closeDialog()
    } catch (err) {
      const message = err instanceof Error ? err.message : '导出失败，请稍后重试'
      setError(message)
      toast(`导出失败：${message}`, 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog.Root open={open} onOpenChange={(v) => (v ? setOpen(true) : closeDialog())}>
      <Dialog.Portal>
        <Dialog.Overlay className="modal-overlay" />
        <Dialog.Content
          className="modal"
          aria-describedby={undefined}
          data-export-dialog="true"
          onCloseAutoFocus={(e) => {
            const prev = prevFocusRef.current
            if (prev && prev.isConnected) {
              e.preventDefault()
              prev.focus()
            }
          }}
        >
          <div className="m-head">
            <div>
              <Dialog.Title asChild>
                <h3>导出问答记录</h3>
              </Dialog.Title>
              <p>导出为结构化 JSON 包、Markdown 或 PDF 归档文件，可留存引用片段与校验信息。</p>
            </div>
            <Dialog.Close className="icon-btn" style={{ marginLeft: 'auto' }} title="关闭" aria-label="关闭导出弹窗">
              <X size={18} />
            </Dialog.Close>
          </div>

          <div className="m-body">
            <div>
              <div className="f-label">导出格式</div>
              <div className="fmt-grid">
                {FORMATS.map((f) => (
                  <button
                    key={f.id}
                    type="button"
                    className={`fmt ${format === f.id ? 'on' : ''}`}
                    aria-pressed={format === f.id}
                    onClick={() => setFormat(f.id)}
                  >
                    <div className="fi2">{f.icon}</div>
                    <b>{f.title}</b>
                    <span>{f.desc}</span>
                  </button>
                ))}
              </div>

              <div className="f-label">导出范围</div>
              <div className="opt-list">
                {scopeOptions.map((opt) => {
                  const cbId = `export-scope-${opt.id}`
                  return (
                    <div
                      key={opt.id}
                      className={`opt ${scope === opt.id ? 'on' : ''} ${opt.disabled ? 'disabled' : ''}`}
                    >
                      <Checkbox.Root
                        id={cbId}
                        className="cbx"
                        checked={scope === opt.id}
                        disabled={opt.disabled}
                        aria-label={opt.label}
                        onCheckedChange={(v) => {
                          if (v === true) pickScope(opt.id)
                        }}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            e.preventDefault()
                            e.stopPropagation()
                            if (!e.repeat && !opt.disabled) pickScope(opt.id)
                          }
                        }}
                      >
                        <Checkbox.Indicator>
                          <Check size={10} strokeWidth={3.2} />
                        </Checkbox.Indicator>
                      </Checkbox.Root>
                      <label htmlFor={cbId} className="opt-text">
                        <span>{opt.label}</span>
                        <span className="hint">{opt.hint}</span>
                      </label>
                    </div>
                  )
                })}
              </div>

              <div className="f-label">包含内容</div>
              <div className="opt-list">
                {INCLUDE_ITEMS.map((item) => {
                  const cbId = `export-inc-${item.key}`
                  return (
                    <div
                      key={item.key}
                      className={`opt ${include[item.key] ? 'on' : ''}`}
                    >
                      <Checkbox.Root
                        id={cbId}
                        className="cbx"
                        checked={include[item.key]}
                        aria-label={item.label}
                        onCheckedChange={(v) => {
                          setInclude((prev) => ({ ...prev, [item.key]: v === true }))
                        }}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            e.preventDefault()
                            e.stopPropagation()
                            if (!e.repeat) setInclude((prev) => ({ ...prev, [item.key]: !prev[item.key] }))
                          }
                        }}
                      >
                        <Checkbox.Indicator>
                          <Check size={10} strokeWidth={3.2} />
                        </Checkbox.Indicator>
                      </Checkbox.Root>
                      <label htmlFor={cbId} className="opt-text">
                        <span>{item.label}</span>
                        {item.hint && <span className="hint">{item.hint}</span>}
                      </label>
                    </div>
                  )
                })}
              </div>
            </div>

            <div className="m-preview">
              <div className="ph">导出目录预览</div>
              <div className="tree">
                <div className="d">wensu_export_{rootDate}/</div>
                <div>├─ <span className="idx">manifest.json</span> <span className="c">{`{v:3}`}</span></div>
                <div>├─ <span className="idx">user.json</span></div>
                <div>├─ <span className="idx">chat_session_index.json</span></div>
                <div>└─ <span className="d">chat_sessions/</span></div>
                {visibleItems.map((item, idx) => {
                  const last = idx === visibleItems.length - 1 && hiddenCount <= 0
                  const branch = last ? '└─' : '├─'
                  const cite = item.citation_count > 0 ? `${item.citation_count} 处引用` : '无引用'
                  return (
                    <div key={item.conversation_id}>
                      <div>
                        &nbsp;&nbsp;&nbsp;{branch} <span className="f">{`${shortId(item.conversation_id)}.${ext}`}</span>
                      </div>
                      <div>
                        &nbsp;&nbsp;&nbsp;│&nbsp;&nbsp;<span className="c">{`${item.message_count} 条 · ${cite}`}</span>
                      </div>
                    </div>
                  )
                })}
                {hiddenCount > 0 && (
                  <div>
                    &nbsp;&nbsp;&nbsp;└─ <span className="c">… 另有 {hiddenCount} 条会话</span>
                  </div>
                )}
                {previewItems.length === 0 && (
                  <div>
                    &nbsp;&nbsp;&nbsp;<span className="c">暂无可预览的会话</span>
                  </div>
                )}
              </div>
              <div className="export-divider" />
              <div className="export-meta">
                文件名：<span className="export-file">{fileName}</span>
                <br />
                预计大小（JSON 归档估算）约 {formatSize(effective?.estimated_kb ?? 0)}
                {effective?.estimated_uncompressed_kb != null
                  ? `（解压约 ${formatSize(effective.estimated_uncompressed_kb)}）`
                  : ''}{' '}
                · {effective?.total ?? 0} 条会话
              </div>
            </div>
          </div>

          <div className="m-foot">
            <div className="note">
              <ShieldCheck size={14} />
              导出内容仅包含你上传的文档与问答，不含其他用户数据
            </div>
            {error && <div className="export-error">{error}</div>}
            <button type="button" className="btn" onClick={closeDialog} disabled={busy}>
              取消
            </button>
            <button
              type="button"
              className="btn primary"
              disabled={!exportEnabled}
              onClick={() => void handleExport()}
            >
              <Download size={16} />
              {busy ? '打包导出中…' : '导出'}
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
