import { useEffect } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { Clock, Columns2, Download, Folder, Plus } from 'lucide-react'
import { useConversations, useStats } from '@/api/queries'
import { useUiStore } from '@/store/uiStore'
import { groupConversations, type ConversationGroup } from '@/lib/conversations'
import { resolveUserIdentity } from '@/lib/userIdentity'
import { formatRelativeTime } from '@/lib/utils'
import type { ConversationSummary } from '@/api/types'

/** 侧栏标题截断上限：保留时间后缀的空间，避免同题会话被截成同一条 */
const TITLE_MAX = 18

function truncateTitle(text: string, max = TITLE_MAX): string {
  return text.length > max ? `${text.slice(0, max)}…` : text
}

function ChatGroup({
  label,
  badge,
  items,
}: {
  label: string
  badge?: string
  items: ConversationSummary[]
}) {
  const navigate = useNavigate()
  const activeId = useUiStore((s) => s.conversationId)
  if (items.length === 0) return null
  return (
    <>
      <div className="side-label">
        <span>{label}</span>
        <b>{badge ?? items.length}</b>
      </div>
      {items.map((item) => {
        const display = truncateTitle(item.title || item.first_question || '未命名会话')
        const time = formatRelativeTime(item.updated_at)
        return (
          <div
            key={item.conversation_id}
            className={`chat-item ${activeId === item.conversation_id ? 'on' : ''}`}
            onClick={() => navigate(`/chat/${item.conversation_id}`)}
          >
            <i className="dot" />
            <span>
              <span className="chat-title">{display}</span>
              {time !== '—' && <span className="chat-time">· {time}</span>}
            </span>
          </div>
        )
      })}
    </>
  )
}

const { displayName: USER_DISPLAY_NAME, spaceLabel: USER_SPACE_LABEL } = resolveUserIdentity(
  import.meta.env as Record<string, unknown>,
)

export function Sidebar() {
  const navigate = useNavigate()
  const setExportOpen = useUiStore((s) => s.setExportOpen)
  // 侧栏计数取真实接口；未就绪时不显示角标，避免先闪一个错数字
  const { data: stats } = useStats()
  const { data: conversationPage, isLoading } = useConversations()
  const conversations = conversationPage?.items
  const docCount = stats?.documents
  const historyCount = conversationPage?.total
  const location = useLocation()
  const queryClient = useQueryClient()

  // 路由变化（含新问答创建后 /chat/new → /chat/:id）刷新会话列表与「问答历史」总数角标
  useEffect(() => {
    void queryClient.invalidateQueries({ queryKey: ['conversations'] })
  }, [location.pathname, queryClient])

  const groups = groupConversations(conversations ?? [])

  const navItem = ({
    to,
    icon,
    label,
    count,
  }: {
    to: string
    icon: React.ReactNode
    label: string
    count?: number
  }) => (
    <NavLink to={to} className={({ isActive }) => (isActive ? 'on' : '')}>
      {icon}
      {label}
      {count !== undefined && <span className="cnt">{count}</span>}
    </NavLink>
  )

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">
          <svg viewBox="0 0 24 24" fill="none">
            <path
              d="M5.5 15.5c2.1-2.6 5.4-2.6 7.5 0s5.4 2.6 7.5 0"
              stroke="#fff"
              strokeOpacity=".92"
              strokeWidth="1.5"
              strokeLinecap="round"
            />
            <path
              d="M5.5 10.5c2.1-2.6 5.4-2.6 7.5 0s5.4 2.6 7.5 0"
              stroke="#fff"
              strokeOpacity=".6"
              strokeWidth="1.5"
              strokeLinecap="round"
            />
            <circle cx="16.6" cy="6.4" r="1.9" fill="#ED723F" />
          </svg>
        </div>
        <div className="brand-txt">
          <div className="brand-name">文溯</div>
          <div className="brand-sub">Wensu · Thesis RAG</div>
        </div>
      </div>

      <div className="side-scroll">
        <button className="btn-new" onClick={() => navigate('/')}>
          <Plus size={16} strokeWidth={1.7} />
          新建问答
          <kbd>⌘ K</kbd>
        </button>

        <nav className="side-nav">
          {navItem({ to: '/library', icon: <Folder size={18} />, label: '文档库', count: docCount })}
          {navItem({ to: '/compare', icon: <Columns2 size={18} />, label: '跨文档对比' })}
          {navItem({ to: '/history', icon: <Clock size={18} />, label: '问答历史', count: historyCount })}
        </nav>

        {!isLoading && (conversations ?? []).length === 0 ? (
          <>
            <div className="side-label">
              <span>最近问答</span>
            </div>
            <div className="side-empty">暂无历史问答</div>
          </>
        ) : (
          groups.map((group: ConversationGroup) => (
            <ChatGroup
              key={group.key}
              label={group.label}
              badge={group.key === 'pinned' ? `置顶 ${group.items.length}` : undefined}
              items={group.items}
            />
          ))
        )}
      </div>

      <div className="side-foot">
        <div className="avatar">{USER_DISPLAY_NAME.slice(0, 1)}</div>
        <div className="user-meta">
          <div className="user-name">{USER_DISPLAY_NAME}</div>
          <div className="user-plan">{USER_SPACE_LABEL}</div>
        </div>
        <button className="icon-btn" title="导出全部记录" onClick={() => setExportOpen(true)}>
          <Download size={18} />
        </button>
      </div>
    </aside>
  )
}
