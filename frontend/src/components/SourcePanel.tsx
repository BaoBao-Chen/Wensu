import { useEffect, useRef, useState } from 'react'
import { Copy, Link2, Quote, X } from 'lucide-react'
import type { Citation } from '@/api/types'
import { API_BASE } from '@/api/http'

const TABS = ['原文片段', '章节结构', '命中统计']

interface SourcePanelProps {
  citations: Citation[]
  activeCite: number | null
  onCite: (n: number) => void
  onClose: () => void
}

/** 原始文件地址：契约 §2.5，#page=N 由浏览器 PDF 阅读器定位（不引入 pdf.js） */
function fileUrl(c: Citation): string | null {
  if (!c.doc_id) return null
  const page = c.page_start ?? c.page_end
  return `${API_BASE}/documents/${encodeURIComponent(c.doc_id)}/file${
    page != null ? `#page=${page}` : ''
  }`
}

function pageLabel(c: Citation): string {
  if (c.page_start == null && c.page_end == null) return '页码待定位'
  if (c.page_end != null && c.page_end !== c.page_start) {
    return `第 ${c.page_start}–${c.page_end} 页`
  }
  return `第 ${c.page_start} 页`
}

export function SourcePanel({ citations, activeCite, onCite, onClose }: SourcePanelProps) {
  const [tab, setTab] = useState(0)
  const [copied, setCopied] = useState<number | null>(null)
  const cardRefs = useRef<Record<number, HTMLDivElement | null>>({})

  useEffect(() => {
    if (activeCite == null) return
    const el = cardRefs.current[activeCite]
    el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [activeCite])

  const openOriginal = (c: Citation) => {
    const url = fileUrl(c)
    if (!url) return
    window.open(url, '_blank', 'noopener')
  }

  const copySnippet = async (c: Citation) => {
    try {
      await navigator.clipboard.writeText(c.text_snippet)
      setCopied(c.index)
      window.setTimeout(() => setCopied((v) => (v === c.index ? null : v)), 1600)
    } catch {
      // 剪贴板不可用（如非安全上下文）时静默忽略
    }
  }

  return (
    <aside className={`source-panel ${activeCite === null && citations.length === 0 ? 'hide' : ''}`}>
      <div className="sp-head">
        <div className="sp-title">
          <Quote size={15} />
          原文溯源
        </div>
        <span className="pill orange">{citations.length} 段</span>
        <button className="icon-btn" title="关闭" onClick={onClose}>
          <X size={15} />
        </button>
      </div>

      <div className="sp-tabs">
        {TABS.map((t, i) => (
          <button key={t} className={`sp-tab ${tab === i ? 'on' : ''}`} onClick={() => setTab(i)}>
            {t}
          </button>
        ))}
      </div>

      <div className="sp-body">
        {citations.length === 0 ? (
          <div className="sp-empty">暂无已定位的原文片段</div>
        ) : (
          citations.map((c) => (
            <div
              key={c.index}
              ref={(el) => {
                cardRefs.current[c.index] = el
              }}
              className={`src ${activeCite === c.index ? 'on' : ''}`}
              onClick={() => onCite(c.index)}
            >
              <div className="src-top">
                <div className="src-num">{c.index}</div>
                <div className="src-doc">
                  {c.doc_name || c.source || '未命名文档'}
                  {c.section_path ? ` · ${c.section_path}` : ''}
                </div>
                <div className="src-score">
                  <span>{c.score != null ? c.score.toFixed(2) : '—'}</span>
                  <span className="score-bar">
                    <i style={{ width: `${Math.max(0, Math.min(1, c.score ?? 0)) * 100}%` }} />
                  </span>
                </div>
              </div>
              <div className="quote">
                <div className="meta">
                  {c.section_title || '未标注章节'} · {pageLabel(c)}
                </div>
                {c.text_snippet}
              </div>
              <div className="src-foot">
                <span>{c.page_start != null ? `已定位 PDF p.${c.page_start}` : '页码待定位'}</span>
                {fileUrl(c) && (
                  <span
                    className="link"
                    role="button"
                    tabIndex={0}
                    onClick={(e) => {
                      e.stopPropagation()
                      openOriginal(c)
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') openOriginal(c)
                    }}
                  >
                    <Link2 size={12} />
                    打开原文
                  </span>
                )}
                <span
                  className="link"
                  style={{ marginLeft: 'auto' }}
                  role="button"
                  tabIndex={0}
                  onClick={(e) => {
                    e.stopPropagation()
                    void copySnippet(c)
                  }}
                >
                  <Copy size={12} />
                  {copied === c.index ? '已复制' : '复制'}
                </span>
              </div>
            </div>
          ))
        )}
      </div>
    </aside>
  )
}
