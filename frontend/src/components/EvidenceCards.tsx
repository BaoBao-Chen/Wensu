/**
 * 答案下方内嵌证据卡（C-14）。
 * 复用本轮 citations；点击卡片与答案角标双向联动：``onSelect(index)`` 高亮对应引用。
 * 展示人性化：片段默认 3 行折叠、超出可展开/收起；文件名去扩展名短名 + 悬浮全名。
 */
import { memo, useState } from 'react'
import type { Citation } from '@/api/types'
import { shortDocName, shouldClampSnippet } from '@/lib/chatSnippet'

interface EvidenceCardsProps {
  citations: Citation[]
  activeCite: number | null
  onSelect: (index: number) => void
}

function pageLabel(c: Citation): string {
  if (c.page_start == null) return ''
  if (c.page_end == null || c.page_end === c.page_start) return `PDF 第 ${c.page_start} 页`
  return `PDF 第 ${c.page_start}-${c.page_end} 页`
}

function EvidenceCard({
  c,
  active,
  onSelect,
}: {
  c: Citation
  active: boolean
  onSelect: (index: number) => void
}) {
  const [open, setOpen] = useState(false)
  const clamp = shouldClampSnippet(c.text_snippet)
  const clamped = clamp && !open

  const fullName = c.doc_name || '未命名文档'
  const shortName = shortDocName(c.doc_name) || '未命名文档'

  const toggle = (e: { stopPropagation: () => void }) => {
    e.stopPropagation()
    setOpen((v) => !v)
  }

  return (
    <div
      className={`ev-card${active ? ' on' : ''}`}
      role="button"
      tabIndex={0}
      onClick={() => onSelect(c.index)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') onSelect(c.index)
      }}
    >
      <div className="ev-num">{c.index}</div>
      <div className="ev-body">
        <div className={`ev-txt${clamped ? ' is-clamped' : open ? ' is-open' : ''}`}>
          {c.section_title ? <b>§{c.section_title}：</b> : null}
          {c.text_snippet}
        </div>
        <div className="ev-meta">
          <span className="ev-doc" title={fullName}>
            {shortName}
          </span>
          <span>相关度 {c.score != null ? c.score.toFixed(2) : '—'}</span>
          {pageLabel(c) ? <span>{pageLabel(c)}</span> : null}
        </div>
        {clamp && (
          <button
            type="button"
            className="ev-toggle"
            onClick={toggle}
            onKeyDown={(e) => {
              e.stopPropagation()
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault()
                setOpen((v) => !v)
              }
            }}
          >
            {open ? '收起' : '展开全文'}
          </button>
        )}
      </div>
    </div>
  )
}

function EvidenceCards({ citations, activeCite, onSelect }: EvidenceCardsProps) {
  if (citations.length === 0) return null
  return (
    <div className="evidence">
      {citations.map((c) => (
        <EvidenceCard key={c.chunk_id || c.index} c={c} active={activeCite === c.index} onSelect={onSelect} />
      ))}
    </div>
  )
}

export default memo(EvidenceCards)
