import { useLocation } from 'react-router-dom'
import { Download, MoreHorizontal, PanelRight } from 'lucide-react'
import { useStats } from '@/api/queries'
import { useUiStore } from '@/store/uiStore'

const TITLES: Array<{ match: RegExp; title: string }> = [
  { match: /^\/$/, title: '新建问答' },
  { match: /^\/chat\//, title: '问答' },
  { match: /^\/library/, title: '文档库' },
  { match: /^\/compare/, title: '跨文档对比' },
  { match: /^\/history/, title: '问答历史' },
]

export function Topbar() {
  const location = useLocation()
  const { data: stats } = useStats()
  const sourcePanelOpen = useUiStore((s) => s.sourcePanelOpen)
  const setSourcePanelOpen = useUiStore((s) => s.setSourcePanelOpen)
  const setExportOpen = useUiStore((s) => s.setExportOpen)

  const title = TITLES.find((t) => t.match.test(location.pathname))?.title ?? '新建问答'
  const chunks = stats?.chunks != null ? stats.chunks.toLocaleString('en-US') : '—'
  const coverage =
    stats?.citation_coverage == null ? '—' : `${Math.round(stats.citation_coverage * 100)}%`

  return (
    <header className="topbar">
      <div className="tb-title">{title}</div>
      <div className="tb-meta">
        <span className="tb-sep" />
        <span>
          文档 <em>{stats?.documents ?? '—'}</em>
        </span>
        <span>·</span>
        <span>
          向量片段 <em>{chunks}</em>
        </span>
        <span>·</span>
        <span>
          引用覆盖 <em>{coverage}</em>
        </span>
      </div>

      <div className="tb-right">
        <button
          className={`btn ghost ${sourcePanelOpen ? '' : ''}`}
          title="原文溯源面板"
          onClick={() => setSourcePanelOpen(!sourcePanelOpen)}
        >
          <PanelRight size={18} />
          溯源
        </button>
        <button className="btn" onClick={() => setExportOpen(true)}>
          <Download size={16} />
          导出记录
        </button>
        <button className="icon-btn" title="更多">
          <MoreHorizontal size={18} />
        </button>
      </div>
    </header>
  )
}
