import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import {
  Download,
  Info,
  Keyboard,
  MoreHorizontal,
  PanelRight,
  RefreshCw,
} from 'lucide-react'
import { useHealth, useStats } from '@/api/queries'
import { normalizeHealth } from '@/api/home'
import { useUiStore } from '@/store/uiStore'
import { toast } from '@/store/toastStore'
import { StatValue } from '@/components/ui/StatValue'
import '@/styles/home.css'

const TITLES: Array<{ match: RegExp; title: string }> = [
  { match: /^\/$/, title: '新建问答' },
  { match: /^\/chat\//, title: '问答' },
  { match: /^\/library/, title: '文档库' },
  { match: /^\/compare/, title: '跨文档对比' },
  { match: /^\/history/, title: '问答历史' },
]

/** 真实可用的快捷键清单（与 CommandPalette / 输入框绑定一致） */
const SHORTCUTS: Array<{ keys: string[]; desc: string }> = [
  { keys: ['⌘ K', 'Ctrl K'], desc: '打开命令面板' },
  { keys: ['↑', '↓'], desc: '在命令面板中选择条目' },
  { keys: ['Enter'], desc: '打开选中条目 / 发送提问' },
  { keys: ['Shift + Enter'], desc: '提问框内换行' },
  { keys: ['Esc'], desc: '关闭当前浮层 / 命令面板' },
]

export function Topbar() {
  const location = useLocation()
  const queryClient = useQueryClient()
  const { data: stats, isLoading } = useStats()
  const health = useHealth()

  const sourcePanelOpen = useUiStore((s) => s.sourcePanelOpen)
  const setSourcePanelOpen = useUiStore((s) => s.setSourcePanelOpen)
  const setExportOpen = useUiStore((s) => s.setExportOpen)

  const [menuOpen, setMenuOpen] = useState(false)
  const [shortcutsOpen, setShortcutsOpen] = useState(false)
  const [infoOpen, setInfoOpen] = useState(false)
  const menuRef = useRef<HTMLDivElement>(null)

  const title = TITLES.find((t) => t.match.test(location.pathname))?.title ?? '新建问答'

  const chunks = stats?.chunks != null ? stats.chunks.toLocaleString('en-US') : null
  // Q-13：只认后端下发的 percentage 字段（一位小数），避免各处两次取整出现 95% / 96%
  const coverage =
    stats?.citation_coverage_percent != null
      ? `${stats.citation_coverage_percent.toFixed(1)}%`
      : stats?.citation_coverage != null
        ? `${(stats.citation_coverage * 100).toFixed(1)}%`
        : null
  const coverageTitle =
    stats?.citation_stats != null
      ? `口径：有引用片段的回答轮次 ${stats.citation_stats.with_citation} / 有答案的回答轮次 ${stats.citation_stats.answered}`
      : '口径：有引用片段的回答轮次 / 有答案的回答轮次'

  // 点击外部 / Esc 关闭「更多」下拉
  useEffect(() => {
    if (!menuOpen) return
    const onDown = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [menuOpen])

  // Esc 关闭快捷键 / 系统信息浮层
  useEffect(() => {
    if (!shortcutsOpen && !infoOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setShortcutsOpen(false)
        setInfoOpen(false)
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [shortcutsOpen, infoOpen])

  const onExport = () => {
    setExportOpen(true)
    setMenuOpen(false)
  }

  const onRefresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ['stats', 'overview'] })
    toast('统计已刷新')
    setMenuOpen(false)
  }

  const sys = normalizeHealth(health.data)
  const infoRows: Array<{ label: string; value: string }> = [
    { label: '模型', value: sys.llmModel ?? '—' },
    { label: '向量模型', value: sys.embeddingModel ?? '—' },
    {
      label: '向量维度',
      value: sys.embeddingDimension != null ? String(sys.embeddingDimension) : '—',
    },
    { label: '切块策略', value: sys.chunkStrategy ?? '—' },
    {
      label: '重排开关',
      value: sys.rerankEnabled == null ? '—' : sys.rerankEnabled ? '开启' : '关闭',
    },
    { label: '重排模型', value: sys.rerankModel ?? '—' },
    {
      label: '证据最低分',
      value: sys.evidenceMinScore != null ? sys.evidenceMinScore.toFixed(2) : '—',
    },
  ]

  return (
    <header className="topbar">
      <div className="tb-title">{title}</div>
      <div className="tb-meta">
        <span className="tb-sep" />
        <span>
          文档 <em><StatValue value={stats?.documents} loading={isLoading} /></em>
        </span>
        <span>·</span>
        <span>
          向量片段 <em><StatValue value={chunks} loading={isLoading} /></em>
        </span>
        <span>·</span>
        <span>
          <span title={coverageTitle}>
            引用覆盖 <em><StatValue value={coverage} loading={isLoading} /></em>
          </span>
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

        {/* G-01 「更多」真实下拉菜单 */}
        <div className="tb-more" ref={menuRef}>
          <button
            type="button"
            className="icon-btn"
            title="更多"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((v) => !v)}
          >
            <MoreHorizontal size={18} />
          </button>
          {menuOpen && (
            <div className="more-menu" role="menu">
              <button type="button" role="menuitem" className="more-item" onClick={onExport}>
                <Download size={15} />
                导出记录
              </button>
              <button
                type="button"
                role="menuitem"
                className="more-item"
                onClick={() => {
                  setShortcutsOpen(true)
                  setMenuOpen(false)
                }}
              >
                <Keyboard size={15} />
                快捷键
              </button>
              <button
                type="button"
                role="menuitem"
                className="more-item"
                onClick={() => {
                  setInfoOpen(true)
                  setMenuOpen(false)
                }}
              >
                <Info size={15} />
                系统信息
              </button>
              <div className="more-sep" />
              <button
                type="button"
                role="menuitem"
                className="more-item"
                onClick={onRefresh}
              >
                <RefreshCw size={15} />
                刷新统计
              </button>
            </div>
          )}
        </div>
      </div>

      {/* 快捷键说明浮层 */}
      {shortcutsOpen && (
        <div className="shell-overlay" onMouseDown={() => setShortcutsOpen(false)}>
          <div
            className="shell-panel"
            role="dialog"
            aria-label="快捷键"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <div className="shell-panel-head">
              <h3>快捷键</h3>
              <button
                type="button"
                className="shell-close"
                aria-label="关闭"
                onClick={() => setShortcutsOpen(false)}
              >
                ×
              </button>
            </div>
            <div className="shortcut-list">
              {SHORTCUTS.map((s) => (
                <div key={s.desc} className="shortcut-row">
                  <span className="shortcut-keys">
                    {s.keys.map((k) => (
                      <kbd key={k}>{k}</kbd>
                    ))}
                  </span>
                  <span className="shortcut-desc">{s.desc}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* 系统信息浮层：字段全部来自 /api/health 真实响应 */}
      {infoOpen && (
        <div className="shell-overlay" onMouseDown={() => setInfoOpen(false)}>
          <div
            className="shell-panel"
            role="dialog"
            aria-label="系统信息"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <div className="shell-panel-head">
              <h3>系统信息</h3>
              <button
                type="button"
                className="shell-close"
                aria-label="关闭"
                onClick={() => setInfoOpen(false)}
              >
                ×
              </button>
            </div>
            <div className="info-list">
              {infoRows.map((row) => (
                <div key={row.label} className="info-row">
                  <span className="info-label">{row.label}</span>
                  <span className="info-value" title={row.value}>
                    {row.value}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </header>
  )
}
