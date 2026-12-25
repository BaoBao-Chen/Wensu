import { useMemo, useState } from 'react'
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
  Sparkles,
} from 'lucide-react'
import { useCompareDetail, useDocuments, exportRecord } from '@/api/queries'
import { API_BASE, API_MODE } from '@/api/http'
import type { CompareEvidence, CompareDetailResult, ExportPayload } from '@/api/types'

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

/** 04 跨文档对比：选择文档后 POST /api/compare/detail，逐文档展示证据卡片、摘要与差异点 */
export function ComparePage() {
  const { data: docs } = useDocuments({ pageSize: 100 })
  const detailMutation = useCompareDetail()
  const [selected, setSelected] = useState<string[]>([])
  const [question, setQuestion] = useState('')
  const [detail, setDetail] = useState<CompareDetailResult | null>(null)
  const [exportOpen, setExportOpen] = useState(false)
  const [exporting, setExporting] = useState<string | null>(null)

  const pickIds = useMemo(() => {
    if (selected.length > 0) return selected
    return (docs ?? []).slice(0, 2).map((d) => d.doc_id)
  }, [docs, selected])

  const toggle = (id: string) =>
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))

  const runCompare = async () => {
    try {
      const res = await detailMutation.mutateAsync({ docIds: pickIds, question: question.trim() || undefined })
      setDetail(res)
    } catch {
      // 后端未就绪 / mock 模式时保持占位骨架
    }
  }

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
          <button className="btn" onClick={() => void runCompare()} disabled={pickIds.length < 2 || detailMutation.isPending}>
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
          disabled={pickIds.length < 2 || detailMutation.isPending}
        >
          {detailMutation.isPending ? <Loader2 size={16} className="spin" /> : <Columns2 size={16} />}
          开始对比
        </button>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 10, margin: '6px 0 16px' }}>
        <span className="stage-badge">
          {API_MODE === 'mock' ? 'Mock 模式 · 未接真实对比' : hasResult ? `命中片段 ${detail.docs.reduce((n, d) => n + d.evidence_count, 0)} 段` : '对比结果待后端返回'}
        </span>
        {!hasResult && (
          <span style={{ fontSize: 11.5, color: 'var(--ink-3)' }}>
            结果依赖 <code style={{ fontFamily: 'var(--mono)' }}>POST /api/compare/detail</code> 的逐文档证据、摘要与差异点。
          </span>
        )}
      </div>

      {hasResult ? (
        <div className="cmp-detail">
          <div className="cmp-cols">
            {detail.docs.map((doc) => (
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
              <p>{detail.conclusion || '暂无总体结论'}</p>
            </div>
            <div className="cmp-diff-card">
              <div className="lbl">差异点 · {detail.differences.length}</div>
              {detail.differences.length > 0 ? (
                <ul className="cmp-diff-list">
                  {detail.differences.map((d, i) => (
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
