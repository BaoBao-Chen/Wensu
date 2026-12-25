import { NavLink, useNavigate } from 'react-router-dom'
import { Clock, Columns2, Download, Folder, Plus } from 'lucide-react'
import { useConversations, useStats } from '@/api/queries'
import { useUiStore } from '@/store/uiStore'

interface ChatItem {
  id: string
  title: string
}

const PINNED: ChatItem[] = [
  { id: 'conv_01', title: '第三章架构与用例一致性核查' },
  { id: 'conv_02', title: '与《传染病模型的稳定性分析》方法对比' },
  { id: 'conv_03', title: '化工仿真与定位监控方案对比' },
  { id: 'conv_04', title: '第五章实验数据是否支撑结论' },
  { id: 'conv_05', title: '功能模块怎么划分更合理' },
  { id: 'conv_06', title: '摘要与结论指标不一致' },
]

const TODAY: ChatItem[] = [
  { id: 'conv_07', title: '文献综述部分时间线梳理' },
  { id: 'conv_08', title: '系统功能模块划分建议' },
  { id: 'conv_09', title: '向量库选型对比（FAISS/Milvus）' },
]

const RECENT: ChatItem[] = [
  { id: 'conv_10', title: '摘要与结论的表述冲突' },
  { id: 'conv_11', title: '第四章界面设计说明' },
]

function BrandMark() {
  return (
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
  )
}

function ChatGroup({
  label,
  count,
  badge,
  items,
}: {
  label: string
  count: number
  badge?: string
  items: ChatItem[]
}) {
  const navigate = useNavigate()
  const activeId = useUiStore((s) => s.conversationId)
  return (
    <>
      <div className="side-label">
        <span>{label}</span>
        <b>{badge ?? count}</b>
      </div>
      {items.map((item) => (
        <div
          key={item.id}
          className={`chat-item ${activeId === item.id ? 'on' : ''}`}
          onClick={() => navigate(`/chat/${item.id}`)}
        >
          <i className="dot" />
          <span>{item.title}</span>
        </div>
      ))}
    </>
  )
}

export function Sidebar() {
  const navigate = useNavigate()
  const setExportOpen = useUiStore((s) => s.setExportOpen)
  // 侧栏计数取真实接口，语料扩到 31 篇后不再写死；未就绪时不显示角标，避免先闪一个错数字
  const { data: stats } = useStats()
  const { data: conversations } = useConversations()
  const docCount = stats?.documents
  const historyCount = conversations?.length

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
        <BrandMark />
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

        <ChatGroup label="最近问答" count={1} badge="置顶 1" items={PINNED} />
        <ChatGroup label="今天" count={3} items={TODAY} />
        <ChatGroup label="7 天内" count={8} items={RECENT} />
      </div>

      <div className="side-foot">
        <div className="avatar">珲</div>
        <div className="user-meta">
          <div className="user-name">李</div>
          <div className="user-plan">本科生 · 毕设空间</div>
        </div>
        <button className="icon-btn" title="导出全部记录" onClick={() => setExportOpen(true)}>
          <Download size={18} />
        </button>
      </div>
    </aside>
  )
}
