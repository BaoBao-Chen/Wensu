import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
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
import { useCompareDetail, useCompareFeasibility, useDocuments, exportRecord } from '@/api/queries'
import { API_BASE, API_MODE } from '@/api/http'
import type { CompareEvidence, CompareDetailResult, ExportPayload, FeasibilityResult } from '@/api/types'
import {
  canProceedDetail,
  describeFeasibilityError,
  degradedNoteText,
  FEASIBILITY_SIGNAL_LABELS,
  formatSignalValue,
} from '@/lib/feasibility'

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

/** 04 跨文档对比：先做可比性预检，通过后 POST /api/compare/detail 逐文档展示证据卡片、摘要与差异点 */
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

  const feasibility = useCompareFeasibility(feasibilityInput)

  const feasibilityData: FeasibilityResult | null = feasibility.data ?? null
  const refused = feasibilityInput != null && feasibility.isSuccess && !forceDetail && feasibilityData != null && !feasibilityData.feasible
  const prechecking = feasibilityInput != null && feasibility.isPending
  const busy = prechecking || detailMutation.isPending

  const pickIds = useMemo(() => {
    if (selected.length > 0) return selected
    return (docs ?? []).slice(0, 2).map((d) => d.doc_id)
  }, [docs, selected])

  const toggle = (id: string) =>
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))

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
    if (force) {
      // 次按钮：绕过预检直接查看详情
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

  const signalRows: SignalRow[] = useMemo(() => {
    if (!feasibilityData) return []
    return [
      { key: 'topic_cosine', label: FEASIBILITY_SIGNAL_LABELS.topic_cosine, value: feasibilityData.components.topic_cosine },
      { key: 'discipline_match', label: FEASIBILITY_SIGNAL_LABELS.discipline_match, value: feasibilityData.components.discipline_match },
      { key: 'term_overlap', label: FEASIBILITY_SIGNAL_LABELS.term_overlap, value: feasibilityData.components.term_overlap },
    ]
  }, [feasibilityData])

  const degradedNote = feasibilityData ? degradedNoteText(feasibilityData.degraded) : null

  const hasResult = detail && detail.docs.length > 0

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
        {(docs ?? []).map((p) => {
          const on = pickIds.includes(p.doc_id)
          return (
            <div
              key={p.doc_id}
              className={`pick ${on ? 'on' : ''}`}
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
          disabled={pickIds.length < 2 || busy}
        >
          {detailMutation.isPending ? <Loader2 size={16} className="spin" /> : <Columns2 size={16} />}
          开始对比
        </button>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 10, margin: '6px 0 16px' }}>
        <span className="stage-badge">
          {API_MODE === 'mock'
            ? 'Mock 模式 · 未接真实对比'
            : hasResult
              ? `命中片段 ${detail!.docs.reduce((n, d) => n + d.evidence_count, 0)} 段`
              : refused
                ? '未通过可比性预检'
                : '对比结果待后端返回'}
        </span>
        {!hasResult && (
          <span style={{ fontSize: 11.5, color: 'var(--ink-3)' }}>
            结果依赖 <code style={{ fontFamily: 'var(--mono)' }}>POST /api/compare/feasibility</code> 与{' '}
            <code style={{ fontFamily: 'var(--mono)' }}>POST /api/compare/detail</code> 的逐文档证据、摘要与差异点。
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
