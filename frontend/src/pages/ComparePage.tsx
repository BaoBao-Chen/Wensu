import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import {
  Check,
  ChevronDown,
  Columns2,
  Download,
  FileJson,
  FileText,
  FileDown,
  Link2,
  Loader2,
  Plus,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from 'lucide-react'
import {
  useCompareDetail,
  useCompareFeasibility,
  useDocuments,
  useFeasibilityMatrix,
  exportRecord,
} from '@/api/queries'
import { API_BASE } from '@/api/http'
import type {
  CompareEvidence,
  CompareDetailResult,
  ExportPayload,
  FeasibilityResult,
  FeasibilityMatrixItem,
} from '@/api/types'
import {
  canProceedDetail,
  describeFeasibilityError,
  degradedNoteText,
  FEASIBILITY_SIGNAL_LABELS,
  formatSignalValue,
} from '@/lib/feasibility'
import {
  buildMatrixIndex,
  deriveCandidate,
  getPair,
  isSelectable,
  resolveMachine,
  type DerivedCandidate,
} from '@/lib/feasibilityMatrix'
import '@/styles/compare-feasibility.css'

const PLACEHOLDERS = [
  { icon: <Columns2 size={18} />, title: '维度对齐表', desc: '研究问题 / 方法 / 数据集 / 指标 / 结论 / 局限，差异单元格橙色标出' },
  { icon: <Sparkles size={18} />, title: '差异卡片', desc: '按方法差异 / 指标口径 / 可复用三类聚合，附双方原文出处' },
  { icon: <Download size={18} />, title: '对比结论与对齐度', desc: '互补关系小结、维度对齐度，可插入论文第二章' },
]

const EXPORT_FORMATS = [
  { id: 'md' as const, title: 'Markdown', desc: '带引用锚点的 .md', icon: <FileText size={15} /> },
  { id: 'json' as const, title: 'JSON', desc: '结构化数据包 .json', icon: <FileJson size={15} /> },
  { id: 'pdf' as const, title: 'PDF', desc: '内嵌中文字体的报告 .pdf', icon: <FileDown size={15} /> },
]

/** 原文地址：契约 §2.5，#page=N 由浏览器 PDF 阅读器定位（复用问答溯源链路） */
function fileUrl(ev: CompareEvidence): string | null {
  if (!ev.doc_id) return null
  const page = ev.page_start ?? ev.page_end
  return `${API_BASE}/documents/${encodeURIComponent(ev.doc_id)}/file${page != null ? `#page=${page}` : ''}`
}

function pageLabel(ev: CompareEvidence): string {
  if (ev.page_start == null && ev.page_end == null) return '页码不详'
  if (ev.page_end != null && ev.page_end !== ev.page_start) return `第 ${ev.page_start}–${ev.page_end} 页`
  return `第 ${ev.page_start} 页`
}

interface SignalRow {
  key: keyof typeof FEASIBILITY_SIGNAL_LABELS
  label: string
  value: number | null
}

/** 04 跨文档对比：整矩阵本地派生候选；通过预检后 POST /api/compare/detail 逐文档展示证据卡片、摘要与差异点 */
export function ComparePage() {
  const navigate = useNavigate()
  const { data: docs } = useDocuments({ pageSize: 100 })
  const detailMutation = useCompareDetail()

  const [selected, setSelected] = useState<string[]>([])
  const [question, setQuestion] = useState('')
  const [detail, setDetail] = useState<CompareDetailResult | null>(null)
  const [exportOpen, setExportOpen] = useState(false)
  const [exporting, setExporting] = useState<string | null>(null)
  const [feasibilityInput, setFeasibilityInput] = useState<{ leftDocId: string; rightDocId: string; nonce: number } | null>(null)
  const [feasibilityError, setFeasibilityError] = useState<{ title: string; message: string } | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [forceDetail, setForceDetail] = useState(false)

  const queryClient = useQueryClient()
  // 整矩阵快照：进页面拉一次；切换首篇只在本地索引派生，不发逐篇请求
  const matrixQuery = useFeasibilityMatrix()
  const matrix = matrixQuery.data ?? null
  const MATRIX_KEY = ['compare', 'feasibility', 'matrix'] as const

  // 版本比对：挂载后 / 每次提交前各比对一次；后端矩阵版本变化则失效重拉，避免页面开着用旧结论
  const syncMatrixVersion = useCallback(async () => {
    try {
      const r = await fetch(`${API_BASE}/compare/feasibility/matrix`)
      if (!r.ok) return
      const latest = (await r.json()) as { matrix_version?: string }
      if (matrix && latest.matrix_version && latest.matrix_version !== matrix.matrix_version) {
        await queryClient.invalidateQueries({ queryKey: [...MATRIX_KEY] })
      }
    } catch {
      // 离线 / 接口异常不阻断交互
    }
  }, [matrix, queryClient])

  // 挂载后比对一次版本
  useEffect(() => {
    void syncMatrixVersion()
  }, [syncMatrixVersion])
  const allDocIds = useMemo(() => (docs ?? []).map((d) => d.doc_id), [docs])
  const index = useMemo(() => buildMatrixIndex(matrix?.items), [matrix])

  // 五态状态机：EMPTY / EVALUATING / READY / SECOND_SELECTED（REFUSED 为覆盖视图）
  const machine = resolveMachine(selected, matrix, allDocIds)

  // EVALUATING 下记录被点击但未生效的意图，300ms 后给延迟提示
  const [pendingIntent, setPendingIntent] = useState<string | null>(null)
  const [evalHint, setEvalHint] = useState(false)
  useEffect(() => {
    if (machine !== 'EVALUATING') {
      setEvalHint(false)
      setPendingIntent(null)
      return
    }
    const timer = window.setTimeout(() => setEvalHint(true), 300)
    return () => window.clearTimeout(timer)
  }, [machine])

  const feasibility = useCompareFeasibility(feasibilityInput)

  const feasibilityData: FeasibilityResult | null = feasibility.data ?? null
  const refused = feasibilityInput != null && feasibility.isSuccess && !forceDetail && feasibilityData != null && !feasibilityData.feasible
  const prechecking = feasibilityInput != null && feasibility.isPending
  const busy = prechecking || detailMutation.isPending

  const pickIds = selected

  /** 本地派生某篇与首篇的结论（仅选一篇时） */
  const candFor = (id: string): DerivedCandidate | undefined => {
    if (selected.length !== 1) return undefined
    return deriveCandidate(index, selected[0], id)
  }

  const toggle = (id: string) => {
    // EVALUATING：其余卡片禁选，点击不改 selection，仅记录意图
    if (machine === 'EVALUATING') {
      setPendingIntent(id)
      return
    }
    if (selected.includes(id)) {
      // 取消：回到 EMPTY；不清矩阵缓存，再选直接进 READY
      setSelected((prev) => prev.filter((x) => x !== id))
      return
    }
    if (selected.length >= 2) return
    // 首篇已选中后，只有矩阵明确判为可比的卡片可点
    if (selected.length === 1 && !isSelectable(candFor(id))) return
    setSelected((prev) => [...prev, id])
  }

  const highlightActive = machine === 'READY'
  const canSubmit = pickIds.length >= 2 && !busy
  const submitHint =
    selected.length === 0
      ? '请先选择第一篇文档'
      : machine === 'EVALUATING'
        ? '正在计算可比性，稍后再试'
        : selected.length === 1
          ? '请再选一篇可对比文档'
          : ''

  const runDetail = async () => {
    if (pickIds.length < 2) return
    setDetailError(null)
    try {
      const res = await detailMutation.mutateAsync({ docIds: pickIds, question: question.trim() || undefined })
      setDetail(res)
    } catch (err) {
      setDetailError(err instanceof Error ? err.message : '对比详情请求失败，请重试。')
    }
  }

  const runCompare = async (force = false) => {
    if (pickIds.length < 2) return
    setDetail(null)
    setDetailError(null)
    setFeasibilityError(null)
    setForceDetail(force)
    // 提交前再比对一次矩阵版本；后端 refresh 过则先重拉，避免用旧结论预检
    await syncMatrixVersion()
    if (force) {
      await runDetail()
      return
    }
    // 先调预检；feasible=false 时不发起 /detail，由拒绝态承接
    setFeasibilityInput({ leftDocId: pickIds[0], rightDocId: pickIds[1], nonce: Date.now() })
  }

  // 预检通过后自动进入详情；未通过停留拒绝态，不触发详情请求
  useEffect(() => {
    if (!feasibility.isSuccess || forceDetail || feasibility.data == null) return
    if (canProceedDetail(feasibility.data, false)) void runDetail()
  }, [feasibility.isSuccess, feasibility.data, forceDetail])

  // 预检失败：400 / 404 / 网络异常分别映射可读文案
  useEffect(() => {
    if (feasibility.isError) setFeasibilityError(describeFeasibilityError(feasibility.error))
  }, [feasibility.isError, feasibility.error])

  const buildPayload = (format: 'md' | 'json' | 'pdf'): ExportPayload => {
    const citations = (detail?.docs ?? []).flatMap((d) =>
      d.evidences.map((ev) => ({
        doc_id: ev.doc_id,
        doc_name: ev.doc_name,
        section_title: ev.section_title,
        section_path: ev.section_path,
        page_start: ev.page_start,
        page_end: ev.page_end,
        text_snippet: ev.text_snippet,
        score: ev.score,
      })),
    )
    return {
      kind: 'compare',
      format,
      title: '跨文档对比报告',
      question: detail?.question || question,
      answer: detail?.conclusion || '',
      citations,
      comparison: detail
        ? { conclusion: detail.conclusion, differences: detail.differences, docs: detail.docs }
        : null,
    }
  }

  const onExport = async (format: 'md' | 'json' | 'pdf') => {
    if (!detail || exporting) return
    setExporting(format)
    try {
      await exportRecord(buildPayload(format))
    } catch {
      // 下载失败不打断页面；错误由请求层兜底
    } finally {
      setExporting(null)
      setExportOpen(false)
    }
  }

  // 选中两篇的矩阵结论（拒绝态 / 信号行的兜底来源）
  const pairVerdict: FeasibilityMatrixItem | undefined =
    selected.length === 2 ? getPair(index, selected[0], selected[1]) : undefined

  const signalRows: SignalRow[] = useMemo(() => {
    if (feasibilityData) {
      return [
        { key: 'topic_cosine', label: FEASIBILITY_SIGNAL_LABELS.topic_cosine, value: feasibilityData.components.topic_cosine },
        { key: 'discipline_match', label: FEASIBILITY_SIGNAL_LABELS.discipline_match, value: feasibilityData.components.discipline_match },
        { key: 'term_overlap', label: FEASIBILITY_SIGNAL_LABELS.term_overlap, value: feasibilityData.components.term_overlap },
      ]
    }
    if (pairVerdict) {
      return [
        { key: 'topic_cosine', label: FEASIBILITY_SIGNAL_LABELS.topic_cosine, value: pairVerdict.cos_theme },
        { key: 'discipline_match', label: FEASIBILITY_SIGNAL_LABELS.discipline_match, value: pairVerdict.discipline_agree },
        { key: 'term_overlap', label: FEASIBILITY_SIGNAL_LABELS.term_overlap, value: pairVerdict.term_jaccard },
      ]
    }
    return []
  }, [feasibilityData, pairVerdict])

  const degradedNote = feasibilityData
    ? degradedNoteText(feasibilityData.degraded)
    : pairVerdict
      ? degradedNoteText(pairVerdict.degraded)
      : null

  const hasResult = detail && detail.docs.length > 0
  const matrixRefreshing = matrix?.refreshing ?? false

  return (
    <section className="view cmp-view">
      <div className="page-head">
        <div>
          <span className="eyebrow">CROSS DOCUMENT · 差异对照</span>
          <h1 className="page-title">跨文档对比</h1>
          <p className="page-sub">选择 2–4 篇文档，按统一题面对齐方法、数据与结论；差异处会标注双方原文出处。</p>
        </div>
        <div className="head-actions">
          <button className="btn" onClick={() => void runCompare()} disabled={pickIds.length < 2 || busy}>
            <RefreshCw size={16} />
            换一组维度
          </button>
          <div className="export-drop">
            <button
              className="btn primary"
              onClick={() => setExportOpen((v) => !v)}
              disabled={!hasResult}
            >
              {exporting ? <Loader2 size={16} className="spin" /> : <Download size={16} />}
              导出对比报告
              <ChevronDown size={14} className={exportOpen ? 'chev on' : 'chev'} />
            </button>
            {exportOpen && (
              <div className="export-menu">
                {EXPORT_FORMATS.map((f) => (
                  <button key={f.id} onClick={() => void onExport(f.id)} disabled={exporting !== null}>
                    <span className="fi">{f.icon}</span>
                    <span className="f-txt">
                      <b>{f.title}</b>
                      <span>{f.desc}</span>
                    </span>
                    {exporting === f.id && <Loader2 size={14} className="spin" />}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="cmp-picker">
        {(docs ?? []).length === 0 && <span className="cmp-empty">暂无可选文档</span>}
        {(docs ?? []).map((p) => {
          const on = pickIds.includes(p.doc_id)
          const cand = candFor(p.doc_id)
          const blocked = highlightActive && cand?.state === 'blocked'
          const unknown = highlightActive && cand?.state === 'unknown'
          const cls = [
            'pick',
            on ? 'on' : '',
            highlightActive && !on && cand != null
              ? cand.state === 'feasible'
                ? 'pick--feasible'
                : cand.state === 'blocked'
                  ? 'pick--blocked'
                  : 'pick--unknown'
              : '',
          ]
            .filter(Boolean)
            .join(' ')
          const reason = cand?.reason
          return (
            <div
              key={p.doc_id}
              className={cls}
              data-reason={blocked || unknown ? reason : undefined}
              title={blocked || unknown ? reason : undefined}
              aria-disabled={blocked || unknown || machine === 'EVALUATING' || undefined}
              aria-pressed={on || undefined}
              onClick={() => toggle(p.doc_id)}
            >
              <span className="cb">
                <Check size={10} />
              </span>
              {p.doc_name}
              <span className="pg">{p.pages != null ? `${p.pages}p` : '—'}</span>
            </div>
          )
        })}
        <div className="pick add">
          <Plus size={15} />
          添加文档
        </div>
        <span style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--ink-4)' }}>
          已选 {pickIds.length} 篇
        </span>
      </div>

      {machine === 'EVALUATING' && evalHint && (
        <div className="cmp-eval-hint" role="status">
          <Loader2 size={13} className="spin" />
          正在后台计算可比性，候选卡片稍后解锁{pendingIntent ? `（已记录待选：${pendingIntent.slice(0, 8)}…）` : ''}
        </div>
      )}

      <div className="cmp-question-row">
        <input
          className="cmp-question"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="对比题面（可选）：这些文档在研究内容、方法、主要结果与局限性上有何差异？"
        />
        <button
          className="btn primary cmp-run"
          onClick={() => void runCompare()}
          disabled={!canSubmit || machine === 'EVALUATING'}
        >
          {detailMutation.isPending ? <Loader2 size={16} className="spin" /> : <Columns2 size={16} />}
          {selected.length === 0 ? '请先选择第一篇文档' : selected.length === 1 ? '请再选一篇文档' : '开始对比'}
        </button>
        {submitHint && (
          <span className="cmp-run-hint" role="status">
            {submitHint}
          </span>
        )}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 10, margin: '6px 0 16px' }}>
        <span className="stage-badge">
          {hasResult
            ? `命中片段 ${detail!.docs.reduce((n, d) => n + d.evidence_count, 0)} 段`
            : refused
              ? '未通过可比性预检'
              : matrixRefreshing
                ? '矩阵正在补算，部分候选暂不可选'
                : '对比结果待后端返回'}
        </span>
        {!hasResult && (
          <span style={{ fontSize: 11.5, color: 'var(--ink-3)' }}>
            候选结论来自整矩阵快照{' '}
            <code style={{ fontFamily: 'var(--mono)' }}>GET /api/compare/feasibility/matrix</code>
            {matrix?.matrix_version ? `（v${matrix.matrix_version.slice(0, 8)}）` : ''}
          </span>
        )}
      </div>

      {hasResult ? (
        <div className="cmp-detail">
          <div className="cmp-cols">
            {detail!.docs.map((doc) => (
              <div className="cmp-doc" key={doc.doc_id}>
                <div className="cmp-doc-head">
                  <span className="cmp-doc-name" title={doc.doc_name}>{doc.doc_name}</span>
                  <span className="cmp-doc-count">{doc.evidence_count} 段证据</span>
                </div>
                <div className="cmp-doc-summary">{doc.summary}</div>

                {doc.found ? (
                  <div className="ev-list">
                    {doc.evidences.map((ev) => (
                      <div className="ev-card" key={ev.chunk_id}>
                        <div className="ev-meta">
                          <span className="ev-page">p.{ev.page_start ?? ev.page_end ?? '—'}</span>
                          <span className="ev-path">{ev.section_path || ev.section_title || '未标注章节'}</span>
                          <span className="ev-score">{ev.score.toFixed(2)}</span>
                        </div>
                        <div className="ev-text">{ev.text}</div>
                        <div className="ev-foot">
                          {fileUrl(ev) && (
                            <a
                              className="ev-link"
                              href={fileUrl(ev) ?? '#'}
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              <Link2 size={12} />
                              打开原文（{pageLabel(ev)}）
                            </a>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="ev-empty">该文档在本题下未检索到有效证据</div>
                )}
              </div>
            ))}
          </div>

          <aside className="cmp-rail">
            <div className="sum-card">
              <div className="lbl">对比结论</div>
              <p>{detail!.conclusion || '暂无总体结论'}</p>
            </div>
            <div className="cmp-diff-card">
              <div className="lbl">差异点 · {detail!.differences.length}</div>
              {detail!.differences.length > 0 ? (
                <ul className="cmp-diff-list">
                  {detail!.differences.map((d, i) => (
                    <li key={i}>
                      <span className="diff-dot" />
                      {d}
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="ev-empty">暂无标注差异</div>
              )}
            </div>
          </aside>
        </div>
      ) : refused ? (
        <div className="cmp-refuse">
          <div className="cmp-refuse-head">
            <span className="cmp-refuse-ico">
              <ShieldAlert size={18} />
            </span>
            <div>
              <span className="eyebrow">COMPARABILITY · 可比性预检</span>
              <h2 className="cmp-refuse-title">这两篇不适合直接对比</h2>
              <p className="cmp-refuse-reason">{feasibilityData.reason}</p>
            </div>
          </div>

          <div className="cmp-signals">
            {signalRows.map((row) => (
              <div className="sig-row" key={row.key}>
                <span className="sig-label">{row.label}</span>
                <span className="sig-track">
                  <i style={{ width: `${row.value == null ? 0 : Math.round(row.value * 100)}%` }} />
                </span>
                <span className="sig-value">{formatSignalValue(row.value)}</span>
              </div>
            ))}
          </div>

          <div className="cmp-refuse-meta">
            <span>合成分 <b>{feasibilityData.score.toFixed(4)}</b></span>
            <span className="cmp-refuse-sep" />
            <span>阈值 <b>{feasibilityData.threshold.toFixed(4)}</b></span>
          </div>

          {degradedNote && <div className="cmp-refuse-degraded">{degradedNote}</div>}

          <div className="cmp-refuse-actions">
            <button className="btn primary" onClick={() => navigate('/library')}>
              换一篇试试
            </button>
            <button className="btn cmp-refuse-force" onClick={() => void runCompare(true)}>
              强制查看对比详情
            </button>
          </div>
        </div>
      ) : feasibilityError ? (
        <div className="cmp-error">
          <div className="cmp-error-title">{feasibilityError.title}</div>
          <p>{feasibilityError.message}</p>
          <button className="btn sm" onClick={() => void feasibility.refetch()}>
            <RefreshCw size={13} />
            重试
          </button>
        </div>
      ) : detailError ? (
        <div className="cmp-error">
          <div className="cmp-error-title">对比详情请求失败</div>
          <p>{detailError}</p>
          <button className="btn sm" onClick={() => void runDetail()}>
            <RefreshCw size={13} />
            重试
          </button>
        </div>
      ) : busy ? (
        <div className="cmp-skeleton">
          <div className="cmp-skel-card" />
          <div className="cmp-skel-card" />
          <div className="cmp-skel-card" />
        </div>
      ) : (
        <div className="placeholder-grid">
          {PLACEHOLDERS.map((ph) => (
            <div className="placeholder-card" key={ph.title}>
              <div className="ph-ico">{ph.icon}</div>
              <b>{ph.title}</b>
              <span>{ph.desc}</span>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}
