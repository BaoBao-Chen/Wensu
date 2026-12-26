import { useState } from 'react'
import { Download, File, Filter, Pin, Search } from 'lucide-react'
import { useConversations } from '@/api/queries'
import { formatRelativeTime } from '@/lib/utils'
import type { ConversationSummary } from '@/api/types'

const FILTERS = ['全部时间', '今天', '近 7 天', '近 30 天']

function ConversationRow({ conv }: { conv: ConversationSummary }) {
  return (
    <div className="hrow">
      {conv.pinned && <Pin size={14} className="pin" />}
      <div className="hrow-main">
        <div className="hrow-t">{conv.title || conv.first_question || '未命名会话'}</div>
        <div className="hrow-meta">
          {conv.message_count != null && <span>{conv.message_count} 条消息</span>}
          {conv.doc_names.map((d) => (
            <span key={d}>{d}</span>
          ))}
          {conv.badges.map((b) => (
            <span key={b}>{b}</span>
          ))}
        </div>
      </div>
      <span className="hrow-time">{formatRelativeTime(conv.updated_at)}</span>
    </div>
  )
}

/** 05 问答历史：会话列表接 GET /api/conversations；批量置顶/删除/导出仍待接入（契约 §6.1/6.4/6.5） */
export function HistoryPage() {
  const [active, setActive] = useState(0)
  const [keyword, setKeyword] = useState('')
  const { data: items, isLoading, isError } = useConversations({ query: keyword || undefined })

  return (
    <section className="view">
      <div className="page-head">
        <div>
          <span className="eyebrow">History · 可回溯的问答</span>
          <h1 className="page-title">问答历史</h1>
          <p className="page-sub">会话全部保留引用关系，支持检索、置顶、批量导出（格式兼容 DeepSeek 网页版）。</p>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button className="btn">
            <Filter size={16} />
            筛选
          </button>
          <button className="btn primary">
            <Download size={16} />
            导出记录
          </button>
        </div>
      </div>

      <div className="hist-toolbar">
        <div className="search" style={{ flex: '0 0 300px', height: 34 }}>
          <Search size={15} />
          <input
            placeholder="搜索提问内容、文档名或答案关键词"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>
        {FILTERS.map((f, i) => (
          <button
            key={f}
            className={`chip-filter ${active === i ? 'on' : ''}`}
            onClick={() => setActive(i)}
          >
            {f}
          </button>
        ))}
        <span style={{ width: 1, height: 16, background: 'var(--line)', margin: '0 3px' }} />
        <button className="chip-filter">
          <File size={13} />
          按文档筛选
        </button>
        <div style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center' }}>
          <span style={{ fontSize: 11, color: 'var(--ink-4)' }}>共 {items?.length ?? '—'} 条</span>
          <button className="btn sm">批量选择</button>
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 10, margin: '6px 0 16px' }}>
        <span className="stage-badge">批量操作 / 导出待接入</span>
        <span style={{ fontSize: 11.5, color: 'var(--ink-3)' }}>
          列表已接 <code style={{ fontFamily: 'var(--mono)' }}>GET /api/conversations</code>；
          批量置顶 / 删除 / 导出待 <code style={{ fontFamily: 'var(--mono)' }}>POST /api/conversations/batch</code> 与{' '}
          <code style={{ fontFamily: 'var(--mono)' }}>/export</code> 就绪后接入。
        </span>
      </div>

      {isError && <div className="sp-empty">会话列表加载失败，稍后重试。</div>}
      {!isError && isLoading && <div className="sp-empty">正在加载会话…</div>}
      {!isError && !isLoading && items?.length === 0 && (
        <div className="sp-empty">还没有历史会话，去首页提第一个问题吧。</div>
      )}
      {items && items.length > 0 && (
        <div className="hist-list">
          {items.map((conv) => (
            <ConversationRow key={conv.conversation_id} conv={conv} />
          ))}
        </div>
      )}
    </section>
  )
}
