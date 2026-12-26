import { useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  ArrowRight,
  BookOpen,
  Check,
  Clock,
  Columns2,
  FileText,
  Send,
  ShieldCheck,
  Upload,
} from 'lucide-react'
import { useStats } from '@/api/queries'
import { useUiStore } from '@/store/uiStore'
import { formatRelativeTime } from '@/lib/utils'
import type { DocumentSummary } from '@/api/types'

const QUICK = [
  {
    to: '/library',
    icon: <Upload size={18} />,
    title: '批量上传文档',
    desc: 'PDF / DOCX 一次拖入，自动识别章节、页码与表格',
  },
  {
    to: '/library',
    icon: <FileText size={18} />,
    title: '章节自动总结',
    desc: '按目录结构逐章生成一句话摘要，可一键导出',
  },
  {
    to: '/compare',
    icon: <Columns2 size={18} />,
    title: '跨文档对比',
    desc: '把两篇文献的方法、数据与结论放进同一张表',
  },
  {
    to: '/history',
    icon: <Clock size={18} />,
    title: '问答历史',
    desc: '检索、置顶、批量导出，格式兼容 DeepSeek',
  },
]

function recentPill(doc: DocumentSummary): { cls: string; text: string } {
  if (doc.status === 'indexed') {
    return { cls: 'jade', text: `已解析 · ${doc.chapters} 章` }
  }
  if (doc.status === 'needs_ocr') {
    return { cls: 'gray', text: '扫描件 · 待 OCR' }
  }
  return { cls: 'orange', text: `解析中 ${doc.progress}%` }
}

export function HomePage() {
  const navigate = useNavigate()
  const { data: stats } = useStats()
  const setQuestion = useUiStore((s) => s.setQuestion)
  const resetConversation = useUiStore((s) => s.resetConversation)

  const [text, setText] = useState('')
  const [deep, setDeep] = useState(true)
  const [forceCite, setForceCite] = useState(true)
  const taRef = useRef<HTMLTextAreaElement>(null)

  const autoResize = () => {
    const ta = taRef.current
    if (ta) {
      ta.style.height = 'auto'
      ta.style.height = `${Math.min(ta.scrollHeight, 160)}px`
    }
  }

  const submit = () => {
    resetConversation()
    setQuestion(text.trim())
    navigate('/chat/new')
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submit()
    }
  }

  const recent = stats?.recent_documents ?? []

  return (
    <section className="view">
      <div className="welcome">
        <div className="hero">
          <span className="eyebrow">Thesis Retrieval · 毕设文献知识库</span>
          <h1>
            把整本毕设交给文溯，
            <br />
            每一句回答都<span className="accent">有据可查</span>。
          </h1>
          <p>
            批量上传 PDF / Word 毕设文档，用自然语言提问。文溯给出答案的同时标注它来自第几页、第几段；没有检索到依据时，它会直接告诉你「文档中没有提到」。
          </p>
          <div className="hero-stats">
            <div className="hs">
              <b>{stats?.documents ?? '—'}</b>
              <span>篇文档</span>
            </div>
            <div className="hs">
              <b>{stats?.chapters ?? '—'}</b>
              <span>个章节</span>
            </div>
            <div className="hs">
              <b>{stats?.chunks != null ? stats.chunks.toLocaleString('en-US') : '—'}</b>
              <span>向量片段</span>
            </div>
            <div className="hs">
              <b>{stats?.unsupported_claims ?? '—'}</b>
              <span>无依据陈述</span>
            </div>
          </div>
        </div>

        <div className="composer">
          <textarea
            ref={taRef}
            rows={2}
            placeholder="针对上传的文档提问，例如：第三章的系统架构和 3.2 节的用例描述一致吗？"
            value={text}
            onChange={(e) => {
              setText(e.target.value)
              autoResize()
            }}
            onKeyDown={onKeyDown}
          />
          <div className="cmp-row">
            <button className="cmp-tool">
              <Upload size={15} />
              上传文档
            </button>
            <button className="cmp-tool">
              <BookOpen size={15} />
              范围：全部文档
            </button>
            <button className={`cmp-tool ${deep ? 'on' : ''}`} onClick={() => setDeep(!deep)}>
              <span className="sw">
                <Check size={9} />
              </span>
              深度检索
            </button>
            <button className={`cmp-tool ${forceCite ? 'on' : ''}`} onClick={() => setForceCite(!forceCite)}>
              <span className="sw">
                <Check size={9} />
              </span>
              强制溯源
            </button>
            <button className="send" title="发送" onClick={submit}>
              <Send size={18} />
            </button>
          </div>
          <div className="cmp-hint">
            <ShieldCheck size={15} />
            强制溯源开启：答案仅由文档片段生成，并逐句标注出处
            <span style={{ marginLeft: 'auto' }}>
              <span className="kbd">Enter</span> 发送 · <span className="kbd">Shift+Enter</span> 换行
            </span>
          </div>
        </div>

        <div className="quick-grid">
          {QUICK.map((q) => (
            <button key={q.title} className="quick" onClick={() => navigate(q.to)}>
              <div className="q-ico">{q.icon}</div>
              <div className="q-title">{q.title}</div>
              <div className="q-desc">{q.desc}</div>
              <ArrowRight size={15} className="q-arrow" />
            </button>
          ))}
        </div>

        <div className="recent">
          <div className="recent-head">
            <h4>最近解析</h4>
            <span className="line" />
            <span style={{ fontSize: 11, color: 'var(--ink-4)' }}>查看全部 →</span>
          </div>
          <div className="recent-list">
            {recent.length === 0 && (
              <div className="sp-empty">暂无最近解析的文档</div>
            )}
            {recent.map((doc) => {
              const pill = recentPill(doc)
              return (
                <div key={doc.doc_id} className="recent-item" onClick={() => navigate('/library')}>
                  <div className={`fi ${doc.file_type === 'docx' ? 'doc' : ''}`}>
                    {doc.file_type.toUpperCase()}
                  </div>
                  <div className="t">{doc.doc_name}</div>
                  <span className={`pill ${pill.cls}`}>
                    {doc.status !== 'indexed' && <i className="live" />}
                    {pill.text}
                  </span>
                  <div className="m">{formatRelativeTime(doc.uploaded_at)}</div>
                </div>
              )
            })}
          </div>
        </div>
      </div>
    </section>
  )
}
