/**
 * 原文溯源面板（C-07）：三个 tab 各自真实内容
 * - 原文片段：本轮引用卡片（沿用既有角标联动）
 * - 章节结构：按 citations 的 doc_id 分组渲染章节树，命中章高亮整条祖先链
 * - 命中统计：真实 retrieval 帧渲染漏斗 + 最高分 + 门槛通过 + 得分四桶分布；
 *   无 retrieval 帧显示空态，禁止编数
 */
import { useMemo, useState, type ReactNode, type MouseEvent } from 'react'
import { useChapters } from '@/api/queries'
import type { Citation, ChapterNode, RetrievalInfo } from '@/api/types'
import { EmptyState } from './ui/EmptyState'
import { shortDocName, shouldClampSnippet } from '@/lib/chatSnippet'

type TabKey = 'citations' | 'chapters' | 'stats'

const TABS: { key: TabKey; label: string }[] = [
  { key: 'citations', label: '原文片段' },
  { key: 'chapters', label: '章节结构' },
  { key: 'stats', label: '命中统计' },
]

interface SourcePanelProps {
  citations: Citation[]
  retrieval: RetrievalInfo | null
  activeCite: number | null
  onCite: (n: number) => void
}

/* ---------------- 章节结构 tab ---------------- */

function collectAncestors(nodes: ChapterNode[], hitIds: Set<string>): Set<string> {
  /** 从命中章向上收集整条祖先链；返回需要高亮的 section_id 集合 */
  const chain = new Set<string>()
  const parentOf = new Map<string, string | null>()
  const walk = (list: ChapterNode[], parent: string | null) => {
    for (const node of list) {
      parentOf.set(node.section_id, parent)
      walk(node.children, node.section_id)
    }
  }
  walk(nodes, null)
  for (const id of hitIds) {
    let cur: string | null | undefined = id
    while (cur) {
      chain.add(cur)
      cur = parentOf.get(cur)
    }
  }
  return chain
}

function ChapterGroup({
  docId,
  citations,
  onCite,
}: {
  docId: string
  citations: Citation[]
  onCite: (n: number) => void
}) {
  const chapters = useChapters(docId)
  const nodes = chapters.data ?? []
  const hitIds = useMemo(
    () => new Set(citations.map((c) => c.section_id).filter(Boolean)),
    [citations],
  )
  const chain = useMemo(() => collectAncestors(nodes, hitIds), [nodes, hitIds])
  const fullName = citations[0]?.doc_name || '未命名文档'
  const docName = shortDocName(citations[0]?.doc_name) || '未命名文档'

  const renderRows = (list: ChapterNode[], depth: number): ReactNode[] =>
    list.flatMap((node) => {
      const hit = chain.has(node.section_id)
      const cite = citations.find((c) => c.section_id === node.section_id)
      return [
        <div
          key={node.section_id || node.title}
          className={`ch-row${hit ? ' hit' : ''}`}
          style={{ paddingLeft: 12 + depth * 16 }}
          role="button"
          tabIndex={0}
          onClick={() => cite && cite.index != null && onCite(cite.index)}
        >
          <span className="ch-dot" />
          <span className="ch-title">{node.title}</span>
          {cite ? <span className="ch-ref">[{cite.index}]</span> : null}
        </div>,
        ...renderRows(node.children, depth + 1),
      ]
    })

  if (nodes.length === 0) {
    return (
      <div className="ch-group">
        <div className="ch-doc" title={fullName}>
          {docName}
        </div>
        <EmptyState compact title="无章节索引" />
      </div>
    )
  }
  return (
    <div className="ch-group">
      <div className="ch-doc" title={fullName}>
        {docName}
      </div>
      {renderRows(nodes, 0)}
    </div>
  )
}

function ChapterTab({ citations, onCite }: { citations: Citation[]; onCite: (n: number) => void }) {
  const groups = useMemo(() => {
    const map = new Map<string, Citation[]>()
    for (const c of citations) {
      const list = map.get(c.doc_id) ?? []
      list.push(c)
      map.set(c.doc_id, list)
    }
    return [...map.entries()]
  }, [citations])

  if (groups.length === 0) {
    return <EmptyState compact title="本轮没有引用章节" hint="追问后命中的章节会在这里成树展示" />
  }
  return (
    <div className="ch-tabs">
      {groups.map(([docId, list]) => (
        <ChapterGroup key={docId} docId={docId} citations={list} onCite={onCite} />
      ))}
    </div>
  )
}

/* ---------------- 命中统计 tab ---------------- */

function FunnelRow({
  label,
  value,
  hint,
  hintText,
}: {
  label: string
  value: string
  hint?: string
  hintText?: string
}) {
  return (
    <div className="stat-row">
      <span className="stat-label">{label}</span>
      <span className="stat-value">{value}</span>
      {hintText ? <span className={`stat-hint ${hint ?? ''}`}>{hintText}</span> : null}
    </div>
  )
}

function StatsTab({ retrieval }: { retrieval: RetrievalInfo | null }) {
  if (!retrieval) {
    return <EmptyState compact title="本轮暂无检索记录" hint="检索完成后这里会展示候选与重排指标" />
  }
  const buckets = retrieval.score_buckets ?? []
  const maxCount = Math.max(1, ...buckets.map((b) => b.count))
  return (
    <div className="stats-tab">
      <div className="stat-block">
        <FunnelRow label="候选片段" value={String(retrieval.candidates ?? 0)} />
        <FunnelRow label="门槛通过" value={String(retrieval.kept ?? 0)} />
        <FunnelRow
          label="证据门槛"
          value={retrieval.gate_threshold != null ? retrieval.gate_threshold.toFixed(2) : '—'}
        />
        <FunnelRow
          label="最高相关度（重排分）"
          value={retrieval.evidence_max_score != null ? retrieval.evidence_max_score.toFixed(2) : '—'}
        />
        <FunnelRow
          label="门槛判定"
          value={retrieval.evidence_passed ? '通过' : '未通过'}
          hint={retrieval.evidence_passed ? 'jade' : 'orange'}
        />
        {retrieval.rerank_model ? (
          <FunnelRow
            label="重排模型"
            value={retrieval.rerank_model}
            hint={retrieval.rerank_degraded ? 'degraded' : undefined}
            hintText={retrieval.rerank_degraded ? '降级' : undefined}
          />
        ) : null}
      </div>

      <div className="stat-block">
        <div className="stat-sub">得分分布（候选片段 · 向量余弦分）</div>
        {buckets.length === 0 ? (
          <EmptyState compact title="无分桶数据" />
        ) : (
          buckets.map((b) => (
            <div key={b.label} className="bucket-row">
              <span className="bucket-label">{b.label}</span>
              <span className="bucket-bar">
                <i style={{ width: `${(b.count / maxCount) * 100}%` }} />
              </span>
              <span className="bucket-count">{b.count}</span>
            </div>
          ))
        )}
      </div>
    </div>
  )
}

/* ---------------- 面板主体 ---------------- */

function SrcCard({
  c,
  active,
  onCite,
}: {
  c: Citation
  active: boolean
  onCite: (n: number) => void
}) {
  const [open, setOpen] = useState(false)
  const clamp = shouldClampSnippet(c.text_snippet)
  const clamped = clamp && !open

  const fullName = c.doc_name || '未命名文档'
  const shortName = shortDocName(c.doc_name) || '未命名文档'

  const toggle = (e: MouseEvent) => {
    e.stopPropagation()
    setOpen((v) => !v)
  }

  return (
    <div
      className={`src${active ? ' on' : ''}`}
      role="button"
      tabIndex={0}
      onClick={() => onCite(c.index)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') onCite(c.index)
      }}
    >
      <div className="src-top">
        <div className="src-num">{c.index}</div>
        <div className="src-doc" title={fullName}>
          {shortName}
        </div>
        <div className="src-score">
          <span>{c.score != null ? c.score.toFixed(2) : '—'}</span>
          <span className="score-bar">
            <i style={{ width: `${c.score != null ? Math.min(100, Math.max(0, c.score * 100)) : 0}%` }} />
          </span>
        </div>
      </div>
      <div className={`quote${clamped ? ' is-clamped' : open ? ' is-open' : ''}`}>
        <div className="meta">
          {c.section_title ? `§${c.section_title} · ` : ''}
          {c.page_start != null ? `第 ${c.page_start} 页` : '页码未知'}
        </div>
        {c.text_snippet}
        {clamp && (
          <button
            type="button"
            className="quote-toggle"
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
      <div className="src-foot">
        <span>{c.page_start != null ? `已定位 PDF p.${c.page_start}` : '未定位页码'}</span>
      </div>
    </div>
  )
}

export function SourcePanel({ citations, retrieval, activeCite, onCite }: SourcePanelProps) {
  const [tab, setTab] = useState<TabKey>('citations')
  return (
    <aside className="source-panel" id="sourcePanel">
      <div className="sp-head">
        <div className="sp-title">原文溯源</div>
        <span className="pill orange">{citations.length} 段</span>
      </div>
      <div className="sp-tabs">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            className={`sp-tab${tab === t.key ? ' on' : ''}`}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div className="sp-body">
        {tab === 'citations' ? (
          citations.length === 0 ? (
            <EmptyState compact title="本轮没有引用片段" />
          ) : (
            <div className="src-list">
              {citations.map((c) => (
                <SrcCard key={c.chunk_id || c.index} c={c} active={activeCite === c.index} onCite={onCite} />
              ))}
            </div>
          )
        ) : null}
        {tab === 'chapters' ? <ChapterTab citations={citations} onCite={onCite} /> : null}
        {tab === 'stats' ? <StatsTab retrieval={retrieval} /> : null}
      </div>
    </aside>
  )
}

export default SourcePanel
