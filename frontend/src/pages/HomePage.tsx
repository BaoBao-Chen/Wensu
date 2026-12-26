import { useRef, useState, type KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import * as Popover from '@radix-ui/react-popover'
import * as Checkbox from '@radix-ui/react-checkbox'
import {
  ArrowRight,
  BookOpen,
  Check,
  Clock,
  Columns2,
  FileText,
  Send,
  ShieldCheck,
  Upload,
} from 'lucide-react'
import { useDocuments, useStats } from '@/api/queries'
import { useUiStore } from '@/store/uiStore'
import { toast } from '@/store/toastStore'
import { formatRelativeTime } from '@/lib/utils'
import { UploadButton } from '@/components/ui/UploadButton'
import { StatValue } from '@/components/ui/StatValue'
import { EmptyState } from '@/components/ui/EmptyState'
import type { DocumentSummary } from '@/api/types'
import '@/styles/home.css'

/** 四张功能入口卡（H-06）：落点由本页契约约定，文档库域按 state 清理 */
const QUICK = [
  {
    key: 'upload',
    icon: <Upload size={18} />,
    title: '批量上传文档',
    desc: 'PDF / DOCX 一次拖入，自动识别章节、页码与表格',
    go: (navigate: ReturnType<typeof useNavigate>) =>
      navigate('/library', { state: { autoUpload: true } }),
  },
  {
    key: 'chapters',
    icon: <FileText size={18} />,
    title: '章节自动总结',
    desc: '按目录结构逐章生成一句话摘要，可一键导出',
    go: (navigate: ReturnType<typeof useNavigate>) =>
      navigate('/library', { state: { focus: 'chapters' } }),
  },
  {
    key: 'compare',
    icon: <Columns2 size={18} />,
    title: '跨文档对比',
    desc: '把两篇文献的方法、数据与结论放进同一张表',
    go: (navigate: ReturnType<typeof useNavigate>) => navigate('/compare'),
  },
  {
    key: 'history',
    icon: <Clock size={18} />,
    title: '问答历史',
    desc: '检索、置顶、批量导出为 JSON / Markdown / PDF 归档',
    go: (navigate: ReturnType<typeof useNavigate>) => navigate('/history'),
  },
]

function recentPill(doc: DocumentSummary): { cls: string; text: string } {
  if (doc.status === 'indexed') {
    return { cls: 'jade', text: `已解析 · ${doc.chapters} 章` }
  }
  if (doc.status === 'needs_ocr') {
    return { cls: 'gray', text: '扫描件 · 待 OCR' }
  }
  return { cls: 'orange', text: `解析中 ${doc.progress}%` }
}

export function HomePage() {
  const navigate = useNavigate()
  const { data: stats, isLoading: statsLoading } = useStats()
  const { data: docsEnvelope, isLoading: docsLoading } = useDocuments({ pageSize: 50 })

  const setQuestion = useUiStore((s) => s.setQuestion)
  const resetConversation = useUiStore((s) => s.resetConversation)

  const [text, setText] = useState('')
  /** H-03 深度检索默认关；开启后召回更宽、重排保留更多 */
  const [deep, setDeep] = useState(false)
  /** H-04 强制溯源默认开；关闭后不强制逐句角标校验 */
  const [forceCite, setForceCite] = useState(true)
  const [selectedDocIds, setSelectedDocIds] = useState<string[]>([])
  const taRef = useRef<HTMLTextAreaElement>(null)

  const docs = docsEnvelope?.items ?? []
  const totalDocs = docsEnvelope?.total ?? docs.length

  const autoResize = () => {
    const ta = taRef.current
    if (ta) {
      ta.style.height = 'auto'
      ta.style.height = `${Math.min(ta.scrollHeight, 160)}px`
    }
  }

  const toggleDoc = (id: string) => {
    setSelectedDocIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    )
  }

  /** 拼首页跳转 URL：q / docs / deep / force，ChatPage 读参数组装真实请求体 */
  const submit = () => {
    const q = text.trim()
    if (!q) return
    resetConversation()
    setQuestion(q)
    const params = new URLSearchParams()
    params.set('q', q)
    if (selectedDocIds.length > 0) params.set('docs', selectedDocIds.join(','))
    if (deep) params.set('deep', '1')
    if (!forceCite) params.set('force', '0')
    navigate(`/chat/new?${params.toString()}`)
  }

  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submit()
    }
  }

  const recent = stats?.recent_documents ?? []

  const rangeLabel =
    selectedDocIds.length === 0
      ? `范围：全部 ${totalDocs} 篇`
      : `范围：已选 ${selectedDocIds.length} 篇`

  const placeholder =
    selectedDocIds.length > 0
      ? `针对 ${selectedDocIds.length} 篇文档提问，例如：第三章的系统架构和 3.2 节的用例描述一致吗？`
      : '针对上传的文档提问，例如：第三章的系统架构和 3.2 节的用例描述一致吗？'

  return (
    <section className="view">
      <div className="welcome">
        <div className="hero">
          <span className="eyebrow">Thesis Retrieval · 毕设文献知识库</span>
          <h1>
            把整本毕设交给文溯，
            <br />
            每一句回答都<span className="accent">有据可查</span>。
          </h1>
          <p>
            批量上传 PDF / Word 毕设文档，用自然语言提问。文溯给出答案的同时标注它来自第几页、第几段；没有检索到依据时，它会直接告诉你「文档中没有提到」。
          </p>
          <div className="hero-stats">
            <div className="hs">
              <b>
                <StatValue value={stats?.documents} loading={statsLoading} />
              </b>
              <span>篇文档</span>
            </div>
            <div className="hs">
              <b>
                <StatValue value={stats?.chapters} loading={statsLoading} />
              </b>
              <span>个章节</span>
            </div>
            <div className="hs">
              <b>
                <StatValue
                  value={stats?.chunks != null ? stats.chunks.toLocaleString('en-US') : null}
                  loading={statsLoading}
                />
              </b>
              <span>向量片段</span>
            </div>
            <div className="hs">
              <b>
                <StatValue value={stats?.unsupported_claims} loading={statsLoading} />
              </b>
              <span>无依据陈述</span>
            </div>
          </div>
        </div>

        <div className="composer">
          <textarea
            ref={taRef}
            rows={2}
            placeholder={placeholder}
            value={text}
            onChange={(e) => {
              setText(e.target.value)
              autoResize()
            }}
            onKeyDown={onKeyDown}
          />
          <div className="cmp-row">
            {/* H-01 上传文档：选文件 → 真实 POST upload-async → 跳文档库看任务卡 */}
            <UploadButton
              label={
                <>
                  <Upload size={15} />
                  上传文档
                </>
              }
              className="cmp-tool"
              title="上传 PDF / DOCX 文档，解析任务在文档库查看"
              onUploaded={() => navigate('/library')}
              onRejected={(items) => {
                if (items.length > 0) toast(items[0].reason, 'error')
              }}
            />

            {/* H-02 范围多选：真实 Popover，勾选结果拼进提问 URL 的 docs 参数 */}
            <Popover.Root>
              <Popover.Trigger asChild>
                <button type="button" className="cmp-tool" title="选择提问范围（可多选）">
                  <BookOpen size={15} />
                  {rangeLabel}
                </button>
              </Popover.Trigger>
              <Popover.Portal>
                <Popover.Content
                  side="bottom"
                  align="start"
                  className="range-pop"
                  sideOffset={6}
                >
                  <div className="range-head">
                    <span>选择提问范围</span>
                    {selectedDocIds.length > 0 && <b>已选 {selectedDocIds.length} 篇</b>}
                  </div>
                  <div className="range-list">
                    {docsLoading && <div className="range-empty">文档加载中…</div>}
                    {!docsLoading && docs.length === 0 && (
                      <div className="range-empty">知识库暂无文档</div>
                    )}
                    {docs.map((doc) => {
                      const checked = selectedDocIds.includes(doc.doc_id)
                      const pill = recentPill(doc)
                      return (
                        <div key={doc.doc_id} className={`range-row ${checked ? 'on' : ''}`}>
                          <Checkbox.Root
                            checked={checked}
                            onCheckedChange={() => toggleDoc(doc.doc_id)}
                            className="range-check"
                            aria-label={doc.doc_name}
                          >
                            <Checkbox.Indicator className="range-check-ind">
                              <Check size={10} strokeWidth={3} />
                            </Checkbox.Indicator>
                          </Checkbox.Root>
                          <div className="range-main">
                            <div className="range-name" title={doc.doc_name}>
                              {doc.doc_name}
                            </div>
                            <span className={`pill ${pill.cls}`}>{pill.text}</span>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                  <div className="range-foot">
                    <button
                      type="button"
                      className="range-clear"
                      disabled={selectedDocIds.length === 0}
                      onClick={() => setSelectedDocIds([])}
                    >
                      清空选择
                    </button>
                    <Popover.Close asChild>
                      <button type="button" className="range-close">
                        完成
                      </button>
                    </Popover.Close>
                  </div>
                </Popover.Content>
              </Popover.Portal>
            </Popover.Root>

            {/* H-03 深度检索：真开关，默认关；开启后 URL 带 deep=1 */}
            <button
              type="button"
              className={`cmp-tool ${deep ? 'on' : ''}`}
              aria-pressed={deep}
              onClick={() => setDeep((v) => !v)}
              title="深度检索：扩大召回 top_k、保留更多重排候选，适合跨文档综合类问题"
            >
              <span className="sw">
                {deep && <Check size={9} />}
              </span>
              深度检索
            </button>

            {/* H-04 强制溯源：真开关，默认开；关闭后 URL 带 force=0 */}
            <button
              type="button"
              className={`cmp-tool ${forceCite ? 'on' : ''}`}
              aria-pressed={forceCite}
              onClick={() => setForceCite((v) => !v)}
              title="强制溯源：答案仅由文档片段生成并逐句标注出处；关闭后不强制逐句角标校验"
            >
              <span className="sw">
                {forceCite && <Check size={9} />}
              </span>
              强制溯源
            </button>

            <button
              type="button"
              className="send"
              title="发送"
              aria-label="发送提问"
              onClick={submit}
            >
              <Send size={18} />
            </button>
          </div>
          <div className="cmp-hint">
            <ShieldCheck size={15} />
            {forceCite
              ? '强制溯源开启：答案仅由文档片段生成，并逐句标注出处'
              : '强制溯源关闭：允许在依据不足时直接说明未提及，不逐句强制角标校验'}
            <span style={{ marginLeft: 'auto' }}>
              <span className="kbd">Enter</span> 发送 · <span className="kbd">Shift+Enter</span>{' '}
              换行
            </span>
          </div>
        </div>

        <div className="quick-grid">
          {QUICK.map((q) => (
            <button
              key={q.key}
              type="button"
              className="quick"
              onClick={() => q.go(navigate)}
            >
              <div className="q-ico">{q.icon}</div>
              <div className="q-title">{q.title}</div>
              <div className="q-desc">{q.desc}</div>
              <ArrowRight size={15} className="q-arrow" />
            </button>
          ))}
        </div>

        <div className="recent">
          <div className="recent-head">
            <h4>最近解析</h4>
            <span className="line" />
            {/* H-05 查看全部：真按钮跳文档库，键盘可达 */}
            <button
              type="button"
              className="recent-all"
              onClick={() => navigate('/library')}
            >
              查看全部 →
            </button>
          </div>
          <div className="recent-list">
            {statsLoading &&
              [0, 1, 2].map((i) => (
                <div key={i} className="recent-item skel-row" aria-label="加载中">
                  <div className="fi skel-pulse" />
                  <div className="t skel-pulse" />
                  <div className="m skel-pulse" />
                </div>
              ))}
            {!statsLoading && recent.length === 0 && (
              <EmptyState title="暂无最近解析的文档" hint="上传文档后，解析记录会出现在这里" />
            )}
            {!statsLoading &&
              recent.map((doc) => {
                const pill = recentPill(doc)
                return (
                  <div
                    key={doc.doc_id}
                    className="recent-item"
                    role="button"
                    tabIndex={0}
                    onClick={() => navigate('/library')}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') navigate('/library')
                    }}
                  >
                    <div className={`fi ${doc.file_type === 'docx' ? 'doc' : ''}`}>
                      {doc.file_type.toUpperCase()}
                    </div>
                    <div className="t">{doc.doc_name}</div>
                    <span className={`pill ${pill.cls}`}>
                      {doc.status !== 'indexed' && <i className="live" />}
                      {pill.text}
                    </span>
                    <div className="m">{formatRelativeTime(doc.uploaded_at)}</div>
                  </div>
                )
              })}
          </div>
        </div>
      </div>
    </section>
  )
}
