import { useEffect, useMemo, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import * as Checkbox from '@radix-ui/react-checkbox'
import { Check, Download, FileJson, FileText, ShieldCheck, X } from 'lucide-react'
import { useUiStore } from '@/store/uiStore'
import { API_BASE } from '@/api/http'
import { toast } from '@/store/toastStore'
import {
  fetchConversationPreview,
  type ConversationPreview,
} from '@/api/exportApi'
import '@/styles/export.css'

type Format = 'json' | 'markdown' | 'pdf'
type Scope = 'current' | 'selected' | 'all'

const FORMATS: Array<{
  id: Format
  title: string
  desc: string
  icon: React.ReactNode
}> = [
  { id: 'json', title: 'JSON 数据包', desc: '兼容 DeepSeek v3 结构，含完整思考链', icon: <FileJson size={16} /> },
  { id: 'markdown', title: 'Markdown', desc: '带引用锚点的 .md，适合放进论文附录', icon: <FileText size={16} /> },
  { id: 'pdf', title: 'PDF 报告', desc: '含原文截图与页码，可直接打印', icon: <Download size={16} /> },
]

const INCLUDE_ITEMS: Array<{
  key: 'citations' | 'retrieval' | 'verification' | 'metadata'
  label: string
  hint?: string
}> = [
  { key: 'retrieval', label: '思考与检索过程' },
  { key: 'citations', label: '引用原文片段与页码', hint: '推荐' },
  { key: 'verification', label: '关联文档清单' },
  { key: 'metadata', label: 'token 用量与耗时统计' },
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
  if (kb >= 1024) return `${(kb / 1024).toFixed(1)} MB`
  return `${Math.round(kb)} KB`
}

export function ExportDialog() {
  const open = useUiStore((s) => s.exportOpen)
  const setOpen = useUiStore((s) => s.setExportOpen)
  const conversationId = useUiStore((s) => s.conversationId)
  const exportPrefill = useUiStore((s) => s.exportPrefill)
  const setExportPrefill = useUiStore((s) => s.setExportPrefill)

  const [format, setFormat] = useState<Format>('json')
  const [scope, setScope] = useState<Scope>('current')
  const [include, setInclude] = useState({
    retrieval: true,
    citations: true,
    verification: true,
    metadata: false,
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [preview, setPreview] = useState<ConversationPreview | null>(null)
  // Q-09：弹窗一打开就并行拉一次「全部会话」的真实规模，避免初始把 0 条 / 0 KB 当数据
  const [allPreview, setAllPreview] = useState<ConversationPreview | null>(null)

  const selectedIds = useMemo(() => exportPrefill?.ids ?? [], [exportPrefill])
  const currentEnabled = Boolean(conversationId)
  const selectedEnabled = selectedIds.length > 0
  // Q-09：「全部会话」卡片始终显示真实规模（单独拉 all 预览，不随当前范围变成 0）
  const allTotal = allPreview?.total ?? preview?.total ?? 0

  // 打开弹窗时：按预填落范围（历史页勾选 → selected），复位错误 / 忙碌态
  useEffect(() => {
    if (!open) return
    setError(null)
    setBusy(false)
    if (exportPrefill?.scope === 'selected' && selectedIds.length > 0) {
      setScope('selected')
    } else {
      setScope(exportPrefill?.scope === 'all' ? 'all' : 'current')
    }
  }, [open, exportPrefill, selectedIds.length])

  // 真实预览：随弹窗开合、范围、当前会话、勾选清单重新拉取
  useEffect(() => {
    if (!open) return
    let cancelled = false
    fetchConversationPreview(scope, conversationId, selectedIds)
      .then((res) => {
        if (!cancelled) setPreview(res)
      })
      .catch(() => {
        if (!cancelled) setPreview({ items: [], total: 0, estimated_kb: 0 })
      })
    return () => {
      cancelled = true
    }
  }, [open, scope, conversationId, selectedIds])

  // Q-09：无论当前选中哪个范围，都把「全部会话」的真实条数/体积拉一次，
  // 用于范围卡片文案与体积预估（此前该卡恒显 0 条 / 0 KB）
  useEffect(() => {
    if (!open) return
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
  }, [open, conversationId])

  const closeDialog = () => {
    setExportPrefill(null)
    setOpen(false)
  }

  const toggleInclude = (key: keyof typeof include) =>
    setInclude((prev) => ({ ...prev, [key]: !prev[key] }))

  const pickScope = (next: Scope) => {
    if (next === 'current' && !currentEnabled) return
    if (next === 'selected' && !selectedEnabled) return
    setScope(next)
  }

  const scopeOptions: Array<{ id: Scope; label: string; hint: string; disabled: boolean }> = [
    {
      id: 'current',
      label: '当前会话',
      hint: currentEnabled ? '本轮问答' : '先在问答页发起一次对话',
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
      hint: `${allTotal} 条会话`,
      disabled: false,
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

  /**
   * Q-03：导出地址（GET + attachment）。
   * 有当前有效范围时给出可点链接；范围无效（没有会话 / 没勾选）时返回 null，
   * 由 onClick 兜底走 onConfirm() 弹出校验错误。
   */
  const exportUrl = useMemo(() => {
    if (scope === 'current' && !conversationId) return null
    if (scope === 'selected' && selectedIds.length === 0) return null
    const params = new URLSearchParams({
      scope,
      format,
      citations: String(include.citations),
      retrieval: String(include.retrieval),
      verification: String(include.verification),
      metadata: String(include.metadata),
    })
    const ids = scope === 'current'
      ? (conversationId ? [conversationId] : [])
      : scope === 'selected'
        ? [...selectedIds]
        : []
    if (ids.length) params.set('ids', ids.join(','))
    if (conversationId) params.set('current_id', conversationId)
    return `${API_BASE}/export/conversations/file?${params.toString()}`
  }, [scope, conversationId, selectedIds, format, include])

  /** 范围非法时只负责给出明确错误文案（链接本身不可用） */
  const onConfirm = async () => {
    if (scope === 'current' && !conversationId) {
      setError('先在问答页发起一次对话，再导出当前会话')
      return
    }
    if (scope === 'selected' && selectedIds.length === 0) {
      setError('先到历史页勾选要导出的会话')
      return
    }
    setError('导出参数异常，请重新选择范围')
  }

  return (
    <Dialog.Root open={open} onOpenChange={(v) => (v ? setOpen(true) : closeDialog())}>
      <Dialog.Portal>
        <Dialog.Overlay className="modal-overlay" />
        <Dialog.Content className="modal" aria-describedby={undefined}>
          <div className="m-head">
            <div>
              <Dialog.Title asChild>
                <h3>导出问答记录</h3>
              </Dialog.Title>
              <p>导出的 JSON 数据包与 DeepSeek 网页版导出结构一致，可直接导入或用于归档。</p>
            </div>
            <Dialog.Close className="icon-btn" style={{ marginLeft: 'auto' }} title="关闭">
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
                {scopeOptions.map((opt) => (
                  <div
                    key={opt.id}
                    className={`opt ${scope === opt.id ? 'on' : ''} ${opt.disabled ? 'disabled' : ''}`}
                    onClick={() => pickScope(opt.id)}
                  >
                    <Checkbox.Root
                      className="cbx"
                      checked={scope === opt.id}
                      onCheckedChange={() => pickScope(opt.id)}
                    >
                      <Checkbox.Indicator>
                        <Check size={10} />
                      </Checkbox.Indicator>
                    </Checkbox.Root>
                    {opt.label}
                    <span className="hint">{opt.hint}</span>
                  </div>
                ))}
              </div>

              <div className="f-label">包含内容</div>
              <div className="opt-list">
                {INCLUDE_ITEMS.map((item) => (
                  <div
                    key={item.key}
                    className={`opt ${include[item.key] ? 'on' : ''}`}
                    onClick={() => toggleInclude(item.key)}
                  >
                    <Checkbox.Root
                      className="cbx"
                      checked={include[item.key]}
                      onCheckedChange={() => toggleInclude(item.key)}
                    >
                      <Checkbox.Indicator>
                        <Check size={10} />
                      </Checkbox.Indicator>
                    </Checkbox.Root>
                    {item.label}
                    {item.hint && <span className="hint">{item.hint}</span>}
                  </div>
                ))}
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
                预计大小 约 {formatSize(effective?.estimated_kb ?? 0)} · {effective?.total ?? 0} 条会话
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
            {/* Q-03：让"导出"本身就是一个真链接（href + download）。
                之前用 blob + a.click()，同一页面会话内第二次导出会被浏览器的
                「多文件自动下载」策略静默拦掉（接口 200、无文件）。
                原生 <a download> 每次都是用户点击的独立下载，不会被拦。 */}
            <a
              className={`btn primary${exportUrl ? '' : ' is-disabled'}`}
              href={exportUrl ?? undefined}
              download={fileName}
              role="button"
              aria-disabled={!exportUrl}
              onClick={(e) => {
                if (!exportUrl) {
                  e.preventDefault()
                  void onConfirm()
                  return
                }
                toast('会话打包已开始下载', 'ok')
                closeDialog()
              }}
            >
              <Download size={16} />
              导出
            </a>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
