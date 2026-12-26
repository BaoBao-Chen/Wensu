/**
 * 答案下方内嵌证据卡（C-14）。
 * 复用本轮 citations；点击卡片与答案角标双向联动：``onSelect(index)`` 高亮对应引用。
 */
import { memo } from 'react'
import type { Citation } from '@/api/types'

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

function EvidenceCards({ citations, activeCite, onSelect }: EvidenceCardsProps) {
  if (citations.length === 0) return null
  return (
    <div className="evidence">
      {citations.map((c) => {
        const active = activeCite === c.index
        return (
          <div
            key={c.chunk_id || c.index}
            className={`ev-card${active ? ' on' : ''}`}
            role="button"
            tabIndex={0}
            onClick={() => onSelect(c.index)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') onSelect(c.index)
            }}
          >
            <div className="ev-num">{c.index}</div>
            <div>
              <div className="ev-txt">
                {c.section_title ? <b>§{c.section_title}：</b> : null}
                {c.text_snippet}
              </div>
              <div className="ev-meta">
                <span>{c.doc_name || '未命名文档'}</span>
                <span>相关度 {c.score != null ? c.score.toFixed(2) : '—'}</span>
                {pageLabel(c) ? <span>{pageLabel(c)}</span> : null}
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}

export default memo(EvidenceCards)
