/**
 * 问答屏（C-01 ~ C-14 / Y-01 / H-02~H-04 前端消费侧）
 *
 * - 多轮：``uiStore.turns`` 是唯一事实来源；每轮一问一答 + 检索证据。
 * - 会话上下文：请求体带 conversation_id / history（最近 6 条）/ doc_ids / deep / force_cite。
 * - 反馈闭环：``message`` 事件落 messageId，两个按钮真实调用并本地翻转，再点撤销传 0。
 * - 历史回读：``/chat/:id`` 回填 turns，历史态不渲染 7 步卡、不触发新流式。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import {
  Check,
  ChevronDown,
  Copy,
  File,
  Plus,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  ThumbsUp,
  Upload,
} from 'lucide-react'
import { postMessageFeedback, startChatStreamV2 } from '@/api/chat'
import { useConversationDetail, useDocuments } from '@/api/queries'
import type {
  ChatTurn,
  Citation,
  ConversationMessage,
  JobHandle,
  RetrievalInfo,
  RetrievalStep,
  Verification,
} from '@/api/types'
import { useUiStore } from '@/store/uiStore'
import { toast } from '@/store/toastStore'
import { copyText } from '@/lib/download'
import MarkdownAnswer from '@/components/MarkdownAnswer'
import SourcePanel from '@/components/SourcePanel'
import EvidenceCards from '@/components/EvidenceCards'
import { UploadButton } from '@/components/ui/UploadButton'
import '@/styles/chat.css'

function formatSeconds(ms: number | null): string {
  return ms == null ? '—' : `${(ms / 1000).toFixed(1)}s`
}

/** 历史消息的 retrieval 元信息可能是 ``{retrieval, verification}`` 包装，拆开回退到字段 */
function unwrapRetrieval(msg: ConversationMessage): {
  retrieval: RetrievalInfo | null
  verification: Verification | null
} {
  const raw = msg.retrieval as unknown as Record<string, unknown> | null
  if (raw && typeof raw === 'object' && ('retrieval' in raw || 'verification' in raw)) {
    return {
      retrieval: (raw.retrieval as RetrievalInfo | null) ?? null,
      verification: (raw.verification as Verification | null) ?? msg.verification ?? null,
    }
  }
  return { retrieval: msg.retrieval ?? null, verification: msg.verification ?? null }
}

function mapHistory(messages: ConversationMessage[]): ChatTurn[] {
  const assistants = messages.filter((m) => m.role === 'assistant')
  return assistants.map((assistant, i) => {
    const user = messages.find(
      (m) => m.role === 'user' && m.turn_index === assistant.turn_index - 1,
    )
    const { retrieval, verification } = unwrapRetrieval(assistant)
    return {
      index: i,
      question: user?.content ?? '',
      answer: assistant.content,
      steps: [],
      citations: assistant.citations ?? [],
      retrieval,
      verification,
      messageId: assistant.id,
      status: 'done',
      feedback: assistant.feedback ?? 0,
      fromHistory: true,
    }
  })
}

function VerificationBadge({ v }: { v: Verification | null }) {
  if (!v) return null
  const unsupported = v.unsupported_claims ?? []
  const refused = !!v.refused_by && v.refused_by !== 'none'
  const ok = v.passed && !refused
  // 后端目前只回「未支撑论断清单」，不回论断总数：有比率用比率，否则不编造数字
  const ratio = v.supported_claim_ratio ?? v.support_score ?? null
  const hasRatio = typeof ratio === 'number' && Number.isFinite(ratio)
  const okText = hasRatio
    ? `${Math.round((ratio as number) * 100)}% 论断对应原文`
    : unsupported.length > 0
      ? `${unsupported.length} 处论断已核对`
      : '已通过溯源校验'
  return ok ? (
    <span className="pill jade">
      <ShieldCheck size={11} />
      {okText}
    </span>
  ) : (
    <span className="pill orange">
      <ShieldAlert size={11} />
      {unsupported.length > 0 ? `${unsupported.length} 处未支撑论断` : '溯源校验未通过'}
    </span>
  )
}

export function ChatPage() {
  const store = useUiStore()
  const {
    turns,
    streaming,
    conversationId,
    citations,
    retrieval,
    activeCite,
    sourcePanelOpen,
  } = store

  const { id } = useParams()
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const isNew = id === 'new' || !id

  // —— URL 首问上下文（只在首帧解析一次）——
  const initRef = useRef<{ q: string; docIds: string[]; deep: boolean; force: boolean } | null>(null)
  if (!initRef.current) {
    initRef.current = {
      q: searchParams.get('q') ?? '',
      docIds: (searchParams.get('docs') ?? '').split(',').filter(Boolean),
      deep: searchParams.get('deep') === '1',
      force: searchParams.get('force') !== '0',
    }
  }

  const [docIds, setDocIds] = useState<string[]>(initRef.current.docIds)
  const [docLabels, setDocLabels] = useState<Record<string, string>>({})
  const [deep, setDeep] = useState(initRef.current.deep)
  const [forceCite, setForceCite] = useState(initRef.current.force)
  const [input, setInput] = useState('')
  const [thinkOpen, setThinkOpen] = useState(true)

  const abortRef = useRef<AbortController | null>(null)
  const clientRef = useRef<{ abort: () => void } | null>(null)
  const streamingRef = useRef(false)
  const startedRef = useRef(false)
  /** Q-01：本页刚建出来的会话 id —— 回读时不要用历史数据覆盖正在展示的流式轮次 */
  const ownConversationRef = useRef<string | null>(null)
  /** Q-02：本轮是「重新生成」，结束时给一次可见反馈 */
  const regenRef = useRef(false)

  // —— 历史会话回读（Y-01 问答页这一半）——
  const detailQuery = useConversationDetail(isNew ? null : id)

  useEffect(() => {
    if (isNew) {
      store.resetConversation()
      return
    }
    if (detailQuery.data) {
      // Q-01：URL 已经切到本页自己刚建的会话时，turns 就是最新事实（含检索步骤），
      // 用历史回填会把这些覆盖掉，所以这里只补 conversationId
      if (ownConversationRef.current === detailQuery.data.conversation_id) {
        store.setConversationId(detailQuery.data.conversation_id)
        return
      }
      const turns = mapHistory(detailQuery.data.messages)
      store.loadTurns(turns)
      store.setConversationId(detailQuery.data.conversation_id)
      // 历史回填态也要让右栏「原文溯源」可用：把最后一个有引用的轮次镜像到当前轮
      const lastWithCite = [...turns].reverse().find((t) => t.citations.length > 0)
      if (lastWithCite) store.setCitations(lastWithCite.citations)
      const lastWithVerify = [...turns].reverse().find((t) => t.verification)
      if (lastWithVerify?.verification) store.setVerification(lastWithVerify.verification)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailQuery.data?.conversation_id, isNew])

  // 文档名映射：已入库列表 + 本次本地上传的文件名
  const docsQuery = useDocuments({ pageSize: 100 })
  const docNameMap = useMemo(() => {
    const m: Record<string, string> = {}
    for (const d of docsQuery.data?.items ?? []) m[d.doc_id] = d.doc_name
    return { ...m, ...docLabels }
  }, [docsQuery.data, docLabels])

  /* ---------------- 事件处理 ---------------- */

  const finishCurrent = () => {
    streamingRef.current = false
    clientRef.current = null
    const last = useUiStore.getState().turns[useUiStore.getState().turns.length - 1]
    const noAnswer = !last?.answer.trim() && last.citations.length === 0
    store.finishTurn(noAnswer ? 'refused' : 'done')
    if (noAnswer) store.setRefused(true)
    // Q-02：重新生成结束要有可见反馈，用户才知道原答案已被替换
    if (regenRef.current) {
      regenRef.current = false
      toast(noAnswer ? '重新生成未得到可用答案，已保留原轮次位置' : '已重新生成，原答案已被新版本替换', noAnswer ? 'error' : 'ok')
    }
  }

  const handleError = (err: Error) => {
    if (abortRef.current?.signal.aborted) return // C-06 停止：保留半截答案，不报错
    streamingRef.current = false
    clientRef.current = null
    store.setError(err.message)
    store.finishTurn('error', err.message)
    toast(err.message, 'error')
  }

  const handleEvent = (type: string, data: unknown) => {
    switch (type) {
      case 'conversation': {
        const cid = (data as { conversation_id: string | null })?.conversation_id
        if (!cid) break
        ownConversationRef.current = cid
        store.setConversationId(cid)
        // Q-01：新会话必须落到自己的 URL（/chat/<id>），这样刷新/回读都指向这条会话，
        // 侧栏也能立刻看到它，而不是让用户以为还并在上一条会话里
        if (isNew) {
          navigate(`/chat/${cid}`, { replace: true })
        }
        break
      }
      case 'citations':
        store.setCitations((data as Citation[]) ?? [])
        break
      case 'steps':
        store.upsertSteps((data as RetrievalStep[]) ?? [])
        break
      case 'retrieval':
        store.setRetrieval((data as RetrievalInfo) ?? null)
        break
      case 'delta':
        store.appendAnswer(typeof data === 'string' ? data : String(data ?? ''))
        break
      case 'verification': {
        const v = (data as Verification) ?? null
        store.setVerification(v)
        store.setRefused(!!v?.refused_by && v.refused_by !== 'none')
        break
      }
      case 'message': {
        const mid = (data as { message_id: string | null })?.message_id
        if (mid) store.setMessageId(mid)
        break
      }
      case 'done':
        finishCurrent()
        break
      case 'error':
        handleError(new Error(typeof data === 'string' ? data : '流式问答出现错误'))
        break
      default:
        break
    }
  }

  const buildHistory = (excludeCurrent: boolean) => {
    let completed = turns.filter((t) => t.status !== 'streaming' && t.answer.trim())
    if (excludeCurrent) completed = completed.slice(0, -1)
    const messages: { role: 'user' | 'assistant'; content: string }[] = []
    for (const t of completed.slice(-3)) {
      messages.push({ role: 'user', content: t.question })
      messages.push({ role: 'assistant', content: t.answer })
    }
    return messages.slice(-6)
  }

  const runTurn = (
    question: string,
    opts: { reuseTurn?: boolean; replaceMessageId?: string | null } = {},
  ) => {
    if (streamingRef.current) return
    const trimmed = question.trim()
    if (!trimmed) return
    if (opts.reuseTurn) {
      store.setStreaming(true)
    } else {
      store.startTurn(trimmed)
    }
    streamingRef.current = true

    const ctrl = new AbortController()
    abortRef.current = ctrl
    clientRef.current = startChatStreamV2(
      {
        question: trimmed,
        conversation_id: conversationId ?? undefined,
        history: buildHistory(!!opts.reuseTurn),
        doc_ids: docIds.length ? docIds : undefined,
        deep,
        force_cite: forceCite,
        // Q-01：/chat/new 的首问显式要求后端新建会话，禁止并进最近那条会话
        new_conversation: isNew ? true : undefined,
        // Q-02：重新生成时原地覆盖这条 assistant 消息，不追加重复轮次
        replace_message_id: opts.replaceMessageId ?? undefined,
      },
      {
        signal: ctrl.signal,
        onEvent: (frame) => handleEvent(frame.event, frame.data),
        onError: handleError,
      },
    )
  }

  // 首问：挂载时自动触发一次（仅新会话且 URL 带 q）
  useEffect(() => {
    if (startedRef.current) return
    startedRef.current = true
    if (isNew && initRef.current?.q) runTurn(initRef.current.q)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /* ---------------- 操作 ---------------- */

  const submit = () => {
    const q = input.trim()
    if (!q || streamingRef.current) return
    setInput('')
    runTurn(q)
  }

  const stop = () => {
    abortRef.current?.abort()
    clientRef.current?.abort()
    streamingRef.current = false
    clientRef.current = null
    store.finishTurn('stopped')
  }

  const regenerate = () => {
    const last = turns[turns.length - 1]
    if (!last || last.status === 'streaming') return
    // Q-02：带着这条 assistant 消息的 id 去覆盖，而不是追加一轮新问答
    const replaceId = last.messageId ?? null
    regenRef.current = true
    store.clearCurrentTurn()
    toast(replaceId ? '正在重新生成，将覆盖上一轮回答' : '正在重新生成…', 'ok')
    runTurn(last.question, { reuseTurn: true, replaceMessageId: replaceId })
  }

  const copyAnswer = async (turn: ChatTurn) => {
    const ok = await copyText(turn.answer)
    toast(ok ? '已复制答案' : '复制失败', ok ? 'ok' : 'error')
  }

  const feedback = async (turn: ChatTurn, next: 1 | -1) => {
    if (!turn.messageId) {
      toast('消息尚未落库，暂不可评价', 'error')
      return
    }
    const value: 1 | -1 | 0 = turn.feedback === next ? 0 : next
    store.setTurnFeedback(turn.index, value)
    try {
      await postMessageFeedback(turn.messageId, value)
    } catch (err) {
      store.setTurnFeedback(turn.index, turn.feedback ?? 0)
      toast(err instanceof Error ? err.message : '反馈提交失败', 'error')
    }
  }

  const removeDoc = (idToRemove: string) => {
    setDocIds((prev) => prev.filter((x) => x !== idToRemove))
    setDocLabels((prev) => {
      const next = { ...prev }
      delete next[idToRemove]
      return next
    })
  }

  const addUploaded = (jobs: JobHandle[]) => {
    setDocIds((prev) => {
      const next = [...prev]
      const labels = { ...docLabels }
      for (const j of jobs) {
        if (j.doc_id && !next.includes(j.doc_id)) next.push(j.doc_id)
        if (j.doc_id) labels[j.doc_id] = j.filename || labels[j.doc_id] || '未命名文档'
      }
      setDocLabels(labels)
      return next
    })
  }

  const handleCite = (n: number) => {
    store.setActiveCite(n)
    store.setSourcePanelOpen(true)
  }

  /* ---------------- 渲染 ---------------- */

  if (!isNew && detailQuery.error) {
    return (
      <section className="view chat">
        <div className="chat-body">
          <div className="thread">
            <div className="msg-refusal">
              <ShieldAlert size={17} />
              <div>
                <b>会话不存在</b>
                <span>该对话可能已被删除，或链接无效。</span>
              </div>
            </div>
          </div>
        </div>
      </section>
    )
  }

  return (
    <section className="view chat">
      <div className="chat-body">
        <div className="chat-scroll">
          <div className="thread">
            {turns.map((turn) => (
              <div key={turn.index}>
                <div className="msg-user">
                  <div className="bubble">
                    {turn.question}
                    <div className="bt">
                      <span>已选 {docIds.length} 篇文档</span>
                    </div>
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
                      <VerificationBadge v={turn.verification} />
                      <span className="pill gray">{turn.citations.length} 段原文</span>
                    </div>
                  </div>

                  {!turn.fromHistory && turn.steps.length > 0 && (
                    <div className={`think ${thinkOpen ? 'open' : ''}`}>
                      <div className="think-head" onClick={() => setThinkOpen(!thinkOpen)}>
                        <Sparkles size={15} />
                        <span>
                          已完成 <b style={{ color: 'var(--jade)' }}>{turn.steps.length} 步</b>{' '}
                          检索核对 · 命中 {turn.citations.length} 个段落
                        </span>
                        <ChevronDown size={15} className="caret" />
                      </div>
                      <div className="think-steps">
                        {turn.steps.map((step) => (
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

                  {turn.status === 'error' && (
                    <div className="msg-refusal">
                      <ShieldAlert size={17} />
                      <div>
                        <b>问答服务暂时不可用</b>
                        <span>{turn.error ?? '未知错误'}</span>
                      </div>
                    </div>
                  )}

                  {turn.status !== 'error' &&
                    turn.verification?.refused_by &&
                    turn.verification.refused_by !== 'none' && (
                      <div className="msg-refusal">
                        <ShieldAlert size={17} />
                        <div>
                          <b>文档中没有找到可支撑该问题的依据</b>
                          <span>拒答原因：{turn.verification.refused_by}</span>
                        </div>
                      </div>
                    )}

                  {turn.status !== 'error' && turn.answer && (
                    <MarkdownAnswer
                      content={turn.answer}
                      activeCite={activeCite}
                      onCite={handleCite}
                      live={turn.status === 'streaming'}
                    />
                  )}

                  <EvidenceCards
                    citations={turn.citations}
                    activeCite={activeCite}
                    onSelect={handleCite}
                  />

                  {turn.status !== 'error' && (store.streamDone || turn.verification) && (
                    <div className="ai-foot">
                      <VerificationBadge v={turn.verification} />
                      {turn.verification?.unsupported_claims?.length ? (
                        <ul className="claim-list">
                          {turn.verification.unsupported_claims.map((c) => (
                            <li key={c}>{c}</li>
                          ))}
                        </ul>
                      ) : null}
                      <button className="act" onClick={() => copyAnswer(turn)}>
                        <Copy size={13} />
                        复制
                      </button>
                      <button
                        className="act"
                        onClick={regenerate}
                        disabled={turn.status === 'streaming'}
                      >
                        <RefreshCw size={13} />
                        重新生成
                      </button>
                      <button
                        className={`act ${turn.feedback === 1 ? 'on' : ''}`}
                        onClick={() => feedback(turn, 1)}
                      >
                        <ThumbsUp size={13} />
                        {turn.feedback === 1 ? '已采纳' : '有帮助'}
                      </button>
                      <button
                        className={`act ${turn.feedback === -1 ? 'on' : ''}`}
                        onClick={() => feedback(turn, -1)}
                      >
                        <ThumbsUp size={13} />
                        {turn.feedback === -1 ? '已反对' : '反对'}
                      </button>
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>

        {sourcePanelOpen && (
          <SourcePanel
            citations={citations}
            retrieval={retrieval}
            activeCite={activeCite}
            onCite={handleCite}
          />
        )}
      </div>

      <div className="composer-wrap">
        <div className="scope-chips">
          {docIds.map((id) => (
            <span className="scope" key={id}>
              <File size={12} />
              {docNameMap[id] || '未命名文档'}
              <span className="x" onClick={() => removeDoc(id)} role="button" aria-label="移除文档">
                ✕
              </span>
            </span>
          ))}
          <UploadButton
            label={
              <>
                <Plus size={12} /> 追加文档
              </>
            }
            className="scope add"
            onUploaded={addUploaded}
          />
        </div>
        <div className="composer">
          <textarea
            rows={1}
            placeholder="继续追问，例如：按你的建议，把 3.2.1 改写一遍"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                submit()
              }
            }}
          />
          <div className="cmp-row">
            <UploadButton
              label={<Upload size={15} />}
              className="cmp-tool"
              title="上传文档到本次上下文"
              onUploaded={addUploaded}
            />
            <button
              type="button"
              className={`cmp-tool${deep ? ' on' : ''}`}
              onClick={() => setDeep((v) => !v)}
            >
              <span className="sw">
                <Check size={9} />
              </span>
              深度检索
            </button>
            <button
              type="button"
              className={`cmp-tool${forceCite ? ' on' : ''}`}
              onClick={() => setForceCite((v) => !v)}
            >
              <span className="sw">
                <Check size={9} />
              </span>
              强制溯源
            </button>
            {streaming ? (
              <button
                type="button"
                className="send stop"
                title="停止生成"
                aria-label="停止生成"
                aria-busy="true"
                onClick={stop}
              >
                <span className="stop-dot" />
              </button>
            ) : (
              <button
                type="button"
                className="send"
                title="发送"
                aria-label="发送"
                onClick={submit}
                disabled={!input.trim()}
              >
                <Send size={18} />
              </button>
            )}
          </div>
        </div>
      </div>
    </section>
  )
}

export default ChatPage
