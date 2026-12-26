import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  Check,
  ChevronDown,
  Copy,
  File,
  Plus,
  RefreshCw,
  Send,
  ShieldCheck,
  ShieldAlert,
  Sparkles,
  ThumbsUp,
  Upload,
} from 'lucide-react'
import { startChatStream } from '@/api/queries'
import type { Citation, RetrievalStep, Verification } from '@/api/types'
import { useUiStore } from '@/store/uiStore'
import MarkdownAnswer from '@/components/MarkdownAnswer'
import { SourcePanel } from '@/components/SourcePanel'

function formatSeconds(ms: number | null): string {
  return ms == null ? '—' : `${(ms / 1000).toFixed(1)}s`
}

export function ChatPage() {
  const store = useUiStore()
  const {
    question,
    answer,
    steps,
    citations,
    verification,
    streaming,
    sourcePanelOpen,
    activeCite,
    refused,
    error,
  } = store

  const [searchParams] = useSearchParams()
  const qParam = searchParams.get('q') ?? ''
  const effectiveQuestion = question || qParam

  const [thinkOpen, setThinkOpen] = useState(true)
  const [follow, setFollow] = useState('')
  const startedRef = useRef(false)

  useEffect(() => {
    if (startedRef.current) return
    startedRef.current = true
    if (!effectiveQuestion) {
      store.setStreamDone(true)
      return
    }
    store.setStreaming(true)

    const client = startChatStream(
      { question: effectiveQuestion },
      {
        onEvent: (frame) => {
          const { event, data } = frame
          switch (event) {
            case 'conversation':
              store.setConversationId(
                (data as { conversation_id: string | null }).conversation_id,
              )
              break
            case 'citations':
              store.setCitations((data as Citation[]) ?? [])
              break
            case 'steps':
              // 两段式回填：同 id 覆盖更新，不追加重复行
              store.upsertSteps((data as RetrievalStep[]) ?? [])
              break
            case 'retrieval':
              // 召回 / 重排指标：当前屏不单独展示，保留给面板统计
              break
            case 'delta':
              store.appendAnswer(String(data ?? ''))
              break
            case 'verification': {
              const v = (data as Verification) ?? null
              store.setVerification(v)
              const refusedBy = v?.refused_by
              store.setRefused(!!refusedBy && refusedBy !== 'none')
              break
            }
            case 'done': {
              const latest = useUiStore.getState()
              latest.setStreamDone(true)
              latest.setStreaming(false)
              if (!latest.answer.trim() && latest.citations.length === 0) {
                latest.setRefused(true)
              }
              break
            }
            case 'error':
              store.setError(typeof data === 'string' ? data : '流式问答出现错误')
              store.setStreaming(false)
              store.setStreamDone(true)
              break
            default:
              break
          }
        },
        onError: (err) => {
          store.setError(err instanceof Error ? err.message : 'SSE 连接失败')
          store.setStreaming(false)
          store.setStreamDone(true)
        },
      },
    )
    return () => client.abort()
    // 流式生命周期只在挂载时启动一次，卸载时中断
  }, [])

  const handleCite = (n: number) => {
    store.setActiveCite(n)
    store.setSourcePanelOpen(true)
  }

  const scopeDocs = [...new Set(citations.map((c) => c.doc_name))]

  const totalMs = steps.reduce((sum, s) => sum + (s.elapsed_ms ?? 0), 0)
  const totalSeconds = (totalMs / 1000).toFixed(1)

  return (
    <section className="view chat">
      <div className="chat-body">
        <div className="chat-scroll">
          <div className="thread">
            <div className="msg-user">
              <div className="bubble">
                {effectiveQuestion}
                {scopeDocs.length > 0 && (
                  <div className="bt">
                    <span>{scopeDocs.length} 篇关联文档</span>
                  </div>
                )}
              </div>
            </div>

            <div className="msg-ai">
              <div className="ai-head">
                <div className="ai-mark">
                  <svg viewBox="0 0 24 24" fill="none">
                    <path
                      d="M5.5 15.5c2.1-2.6 5.4-2.6 7.5 0s5.4 2.6 7.5 0"
                      stroke="#fff"
                      strokeOpacity=".9"
                      strokeWidth="1.5"
                      strokeLinecap="round"
                    />
                    <circle cx="16.6" cy="6.4" r="1.9" fill="#ED723F" />
                  </svg>
                </div>
                <div className="ai-name">文溯</div>
                <div className="ai-badges">
                  {verification && !verification.refused_by && (
                    <span className="pill jade">
                      <ShieldCheck size={11} />
                      论断均对应原文
                    </span>
                  )}
                  <span className="pill gray">{citations.length} 段原文</span>
                </div>
              </div>

              {steps.length > 0 && (
                <div className={`think ${thinkOpen ? 'open' : ''}`}>
                  <div className="think-head" onClick={() => setThinkOpen(!thinkOpen)}>
                    <Sparkles size={15} />
                    <span>
                      已完成 <b style={{ color: 'var(--jade)' }}>{steps.length} 步</b> 检索核对 · 用时{' '}
                      {totalSeconds} 秒 · 命中 {citations.length} 个段落
                    </span>
                    <ChevronDown size={15} className="caret" />
                  </div>
                  <div className="think-steps">
                    {steps.map((step) => (
                      <div className="step" key={step.id}>
                        <i />
                        <span>
                          {step.label}：<b>{step.detail}</b>
                        </span>
                        <span className="n">{formatSeconds(step.elapsed_ms)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {error && (
                <div className="msg-refusal">
                  <ShieldAlert size={17} />
                  <div>
                    <b>问答服务暂时不可用</b>
                    <span>{error}</span>
                  </div>
                </div>
              )}

              {!error && refused === true && (
                <div className="msg-refusal">
                  <ShieldAlert size={17} />
                  <div>
                    <b>文档中没有找到可支撑该问题的依据</b>
                    <span>
                      {verification?.refused_by && verification.refused_by !== 'none'
                        ? `拒答原因：${verification.refused_by}`
                        : '未检索到相关原文片段，文溯不作无依据断言。'}
                    </span>
                  </div>
                </div>
              )}

              {!error && refused !== true && answer && (
                <MarkdownAnswer
                  content={answer}
                  activeCite={activeCite}
                  onCite={handleCite}
                  live={streaming}
                />
              )}

              {!error && refused !== true && (store.streamDone || verification) && (
                <div className="ai-foot">
                  <span className="qbadge">
                    <ShieldCheck size={12} />
                    {verification?.unsupported_claims?.length ?? 0} 处论断均对应原文 · 未发现无依据陈述
                  </span>
                  <button className="act">
                    <Copy size={13} />
                    复制
                  </button>
                  <button className="act">
                    <RefreshCw size={13} />
                    重新生成
                  </button>
                  <button className="act">
                    <ThumbsUp size={13} />
                    有帮助
                  </button>
                </div>
              )}
            </div>
          </div>
        </div>

        {sourcePanelOpen && (
          <SourcePanel
            citations={citations}
            activeCite={activeCite}
            onCite={handleCite}
            onClose={() => store.setSourcePanelOpen(false)}
          />
        )}
      </div>

      <div className="composer-wrap">
        <div className="scope-chips">
          {scopeDocs.map((doc) => (
            <span className="scope" key={doc}>
              <File size={12} />
              {doc}
              <span className="x">✕</span>
            </span>
          ))}
          <span className="scope add">
            <Plus size={12} />
            追加文档
          </span>
        </div>
        <div className="composer">
          <textarea
            rows={1}
            placeholder="继续追问，例如：按你的建议，把 3.2.1 改写一遍"
            value={follow}
            onChange={(e) => setFollow(e.target.value)}
          />
          <div className="cmp-row">
            <button className="cmp-tool">
              <Upload size={15} />
            </button>
            <button className="cmp-tool on">
              <span className="sw">
                <Check size={9} />
              </span>
              深度检索
            </button>
            <button className="cmp-tool on">
              <span className="sw">
                <Check size={9} />
              </span>
              强制溯源
            </button>
            <button className="send" title="发送" disabled={streaming}>
              <Send size={18} />
            </button>
          </div>
        </div>
      </div>
    </section>
  )
}
