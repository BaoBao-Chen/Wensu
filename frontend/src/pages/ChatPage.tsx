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
  ThumbsDown,
  ThumbsUp,
  Upload,
} from 'lucide-react'
import { postMessageFeedback, startChatStreamV2 } from '@/api/chat'
import { request } from '@/api/http'
import { useConversationDetail, useConversations, useDocuments } from '@/api/queries'
import type {
  ChatTurn,
  Citation,
  JobHandle,
  RetrievalInfo,
  RetrievalStep,
  Verification,
} from '@/api/types'
import { useUiStore } from '@/store/uiStore'
import { toast } from '@/store/toastStore'
import { copyText } from '@/lib/download'
import {
  buildHistoryTurns,
  clearInflight,
  decideRecovery,
  describeTurnScope,
  extractStreamError,
  isInflightValid,
  matchRecoveredConversation,
  readInflight,
  refusedByLabel,
  shouldAutoSubmit,
  withConversationId,
  writeInflight,
  type InflightRecord,
  type RecoverableConversation,
} from '@/lib/chatPlanFixes'
import MarkdownAnswer from '@/components/MarkdownAnswer'
import SourcePanel from '@/components/SourcePanel'
import EvidenceCards from '@/components/EvidenceCards'
import { UploadButton } from '@/components/ui/UploadButton'
import '@/styles/chat.css'

/** 空态建议问题：点击只填入输入框，不自动发送 */
const SUGGESTED_QUESTIONS = [
  '第三章的系统架构和 3.2 节的用例描述一致吗？',
  '这篇文献的研究方法有哪些局限？',
  '帮我总结最近章节的核心结论',
]

function formatSeconds(ms: number | null): string {
  return ms == null ? '—' : `${(ms / 1000).toFixed(1)}s`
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
  /** M-016：流式代次标记；旧流回调发现代次不符即丢弃帧，避免串写到新会话 */
  const streamGenRef = useRef(0)
  /** M-050：本轮提问时的 docIds 快照（按轮次 index 记录；历史回读无快照不伪造） */
  const scopeSnapshotRef = useRef<Map<number, string[]>>(new Map())
  /** M-016：上一次路由会话 id，用于识别外部切会话（区别于自身 replace 新建会话） */
  const prevIdRef = useRef<string | undefined>(id)
  /** M-017：sessionStorage 中的进行中首问记录；恢复态下绝不重复 POST */
  const inflightRef = useRef<InflightRecord | null>(null)
  /** M-017：恢复展示态；mode=list 等待列表轮询命中，mode=cid 已定位到会话 */
  const [recoverState, setRecoverState] = useState<{
    q: string
    mode: 'list' | 'cid'
    timedOut?: boolean
  } | null>(null)
  /** M-017：恢复态续跑只触发一次的标记与强制新会话跳转标记 */
  const resumeStartedRef = useRef(false)
  const forceNewNavRef = useRef(false)
  /** M-017：浏览器刷新/关闭页面前置标记（pagehide/beforeunload），卸载断流不得清掉恢复记录 */
  const pageUnloadingRef = useRef(false)
  useEffect(() => {
    const markUnload = () => {
      pageUnloadingRef.current = true
    }
    window.addEventListener('pagehide', markUnload)
    window.addEventListener('beforeunload', markUnload)
    return () => {
      window.removeEventListener('pagehide', markUnload)
      window.removeEventListener('beforeunload', markUnload)
    }
  }, [])

  // —— 历史会话回读（Y-01 问答页这一半）——
  const detailQuery = useConversationDetail(isNew ? null : id)

  useEffect(() => {
    if (isNew) {
      store.resetConversation()
      scopeSnapshotRef.current = new Map()
      return
    }
    if (detailQuery.data) {
      // Q-01：URL 已经切到本页自己刚建的会话时，turns 就是最新事实（含检索步骤），
      // 用历史回填会把这些覆盖掉，所以这里只补 conversationId；
      // 但恢复态（挂载时 turns 为空）仍需回填已落库轮次，不能跳过
      const liveTurns = useUiStore.getState().turns.length > 0
      if (ownConversationRef.current === detailQuery.data.conversation_id && liveTurns) {
        store.setConversationId(detailQuery.data.conversation_id)
        return
      }
      scopeSnapshotRef.current = new Map()
      const turns = buildHistoryTurns(detailQuery.data.messages)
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

  // M-017：恢复态展示到真实轮次载入后自动收起
  useEffect(() => {
    if (recoverState && turns.length > 0) setRecoverState(null)
  }, [recoverState, turns.length])

  /* ---------------- 事件处理 ---------------- */

  /** 中止当前在途流并清流式/重生成标记（不触碰 store 里已落库的半截答案） */
  const abortFlow = () => {
    abortRef.current?.abort()
    clientRef.current?.abort()
    clientRef.current = null
    streamGenRef.current++
    streamingRef.current = false
    regenRef.current = false
    // M-017：浏览器刷新/关闭卸载时保留进行中记录供恢复；用户主动切走/停止才清除
    if (!pageUnloadingRef.current) clearInflight(window.sessionStorage)
  }

  const finishCurrent = () => {
    streamingRef.current = false
    clientRef.current = null
    const state = useUiStore.getState()
    const last = state.turns[state.turns.length - 1]
    // M-016：turns 为空 / last 为 undefined 时短路，不读 undefined.citations
    const noAnswer = !last || (!last.answer?.trim() && (last.citations?.length ?? 0) === 0)
    store.finishTurn(noAnswer ? 'refused' : 'done')
    if (noAnswer) store.setRefused(true)
    // Q-02：重新生成结束要有可见反馈，用户才知道原答案已被替换
    if (regenRef.current) {
      regenRef.current = false
      toast(noAnswer ? '重新生成未得到可用答案，已保留原轮次位置' : '已重新生成，原答案已被新版本替换', noAnswer ? 'error' : 'ok')
    }
    // M-017：流正常结束，清除进行中记录（刷新卸载时不误清）
    if (!pageUnloadingRef.current) clearInflight(window.sessionStorage)
  }

  const handleError = (err: Error) => {
    if (abortRef.current?.signal.aborted || pageUnloadingRef.current) return // C-06 主动停止或页面刷新卸载：不报错、不清恢复记录
    streamingRef.current = false
    regenRef.current = false
    clientRef.current = null
    streamGenRef.current++
    clearInflight(window.sessionStorage)
    const raw = err instanceof Error ? err.message : String(err ?? '')
    // M-016：原始异常只记日志，不把 JS 英文报错原样弹给用户
    console.error('[chat] 流式问答失败：', raw)
    store.setError('回答中断，请稍后重试')
    store.finishTurn('error', '回答中断，请稍后重试')
    toast('回答中断，请稍后重试', 'error')
  }

  const handleEvent = (type: string, data: unknown) => {
    switch (type) {
      case 'conversation': {
        const cid = (data as { conversation_id: string | null })?.conversation_id
        if (!cid) break
        ownConversationRef.current = cid
        store.setConversationId(cid)
        // M-017：回填会话 id 到进行中记录，后续刷新可直接跳该会话回读
        const rec = inflightRef.current
        if (rec) {
          inflightRef.current = withConversationId(rec, cid)
          writeInflight(window.sessionStorage, inflightRef.current)
        }
        if (isNew || forceNewNavRef.current) {
          forceNewNavRef.current = false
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
        handleError(new Error(extractStreamError(data)))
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
    opts: { reuseTurn?: boolean; replaceMessageId?: string | null; forceNew?: boolean } = {},
  ) => {
    if (streamingRef.current) return
    const trimmed = question.trim()
    if (!trimmed) return
    if (opts.forceNew) forceNewNavRef.current = true
    if (opts.reuseTurn) {
      store.setStreaming(true)
    } else {
      store.startTurn(trimmed)
      // M-050：记录本轮提问时的文档范围快照（重生成复用原轮次快照）
      const idx = useUiStore.getState().turns.length - 1
      scopeSnapshotRef.current.set(idx, docIds)
      // M-017：新会话首问（含刷新后的续跑）在发起请求前写入进行中记录
      if (isNew || opts.forceNew) {
        writeInflight(window.sessionStorage, {
          q: trimmed,
          docIds: [...docIds],
          scopeType: docIds.length ? 'selected' : 'all',
          startedAt: Date.now(),
          stage: 'submitting',
          conversationId: null,
          deep,
          force: forceCite,
        })
      }
    }
    streamingRef.current = true

    const ctrl = new AbortController()
    abortRef.current = ctrl
    // M-016：本流代次；后续帧先比对代次，旧流残留回调直接丢弃
    const gen = ++streamGenRef.current
    clientRef.current = startChatStreamV2(
      {
        question: trimmed,
        conversation_id: opts.forceNew ? undefined : conversationId ?? undefined,
        history: buildHistory(!!opts.reuseTurn),
        doc_ids: docIds.length ? docIds : undefined,
        deep,
        force_cite: forceCite,
        // Q-01：/chat/new 的首问与刷新续跑显式要求后端新建会话，禁止并进最近那条会话
        new_conversation: isNew || opts.forceNew ? true : undefined,
        // Q-02：重新生成时原地覆盖这条 assistant 消息，不追加重复轮次
        replace_message_id: opts.replaceMessageId ?? undefined,
      },
      {
        signal: ctrl.signal,
        onEvent: (frame) => {
          if (streamGenRef.current === gen) handleEvent(frame.event, frame.data)
        },
        onError: (err) => {
          if (streamGenRef.current === gen) handleError(err)
        },
      },
    )
  }

  // M-017：挂载恢复 sessionStorage 中的进行中首问（绝不并发重复 POST）：
  // - 锁定刷新前那条流对应的候选会话 cid（后端在流结束时才批量写 user+assistant，故运行中 message_count=0 属正常）；
  // - 候选会话仍在库 → 每 2s 轮询详情直至该轮持久化（最长 75s），完成后直接回填轮次展示，不重新发起生成；
  // - 候选会话被后端按「0 消息空会话」回收（详情 404 或列表持续不存在）→ 说明旧流确实终止且未落库，仅续跑一次新流；
  // - 超时未完成也不自动重发（避免双倍 LLM 调用），保留问题气泡与提示由用户决定下一步。
  useEffect(() => {
    type RecoveredItem = RecoverableConversation & {
      conversation_id?: string
      id?: string
      message_count?: number
    }
    type DetailResp = {
      conversation_id?: string
      messages?: Array<Parameters<typeof buildHistoryTurns>[0][number]>
    }
    const rec = readInflight(window.sessionStorage)
    const decision = decideRecovery(rec, Date.now())
    if (decision.kind === 'none' || !rec) {
      if (rec && !isInflightValid(rec, Date.now())) clearInflight(window.sessionStorage)
      return
    }
    inflightRef.current = rec
    startedRef.current = true // 阻止 URL ?q= 自动首问重复触发
    setRecoverState({ q: rec.q, mode: rec.conversationId ? 'cid' : 'list' })
    let cancelled = false
    let lockedCid: string | null = rec.conversationId || null
    let notFoundSince: number | null = null
    const sleep = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms))

    const loadListMatch = async (): Promise<string | null> => {
      try {
        const data = await request<{ items: RecoveredItem[] }>('/conversations', {
          query: { page: 1, page_size: 20 },
        })
        const items = data?.items ?? []
        const byCid = lockedCid
          ? items.find((c) => (c.conversation_id ?? c.id) === lockedCid)
          : undefined
        const found = byCid ?? items.find((c) => matchRecoveredConversation(c, rec, Date.now()))
        return found ? found.conversation_id ?? found.id ?? null : null
      } catch {
        return lockedCid
      }
    }

    const resumeOnce = () => {
      if (cancelled || resumeStartedRef.current) return
      resumeStartedRef.current = true
      clearInflight(window.sessionStorage)
      if (!isNew) navigate('/chat/new', { replace: true })
      window.setTimeout(() => {
        if (cancelled) return
        setRecoverState(null)
        store.setConversationId(null)
        runTurn(rec.q, { forceNew: true })
      }, 100)
    }

    void (async () => {
      const deadline = Date.now() + 75_000
      while (!cancelled && Date.now() < deadline) {
        if (!lockedCid) {
          const found = await loadListMatch()
          if (cancelled) return
          if (found) {
            lockedCid = found
            notFoundSince = null
            inflightRef.current = withConversationId(rec, found)
            writeInflight(window.sessionStorage, inflightRef.current)
            setRecoverState({ q: rec.q, mode: 'cid' })
          } else {
            if (notFoundSince === null) notFoundSince = Date.now()
            // 候选列表记录持续 4.5s 不存在：旧流从未建库或已被回收 → 续跑一次
            if (Date.now() - notFoundSince >= 4500) {
              resumeOnce()
              return
            }
            await sleep(1000)
            continue
          }
        }

        try {
          const detail = await request<DetailResp>(`/conversations/${lockedCid}`)
          if (cancelled) return
          const msgs = detail?.messages ?? []
          if (msgs.length >= 2 && msgs.some((m) => m.role === 'assistant' && (m.content || '').trim())) {
            const cid = lockedCid
            const builtTurns = buildHistoryTurns(msgs)
            ownConversationRef.current = cid
            store.loadTurns(builtTurns)
            store.setConversationId(cid)
            const lastWithCite = [...builtTurns].reverse().find((t) => t.citations.length > 0)
            if (lastWithCite) store.setCitations(lastWithCite.citations)
            const lastWithVerify = [...builtTurns].reverse().find((t) => t.verification)
            if (lastWithVerify?.verification) store.setVerification(lastWithVerify.verification)
            clearInflight(window.sessionStorage)
            setRecoverState(null)
            navigate(`/chat/${cid}`, { replace: true })
            return
          }
        } catch (err) {
          // 会话已被后端回收（404）：停止空等，只续跑一次新流
          const status = (err as { status?: number })?.status
          if (status === 404) {
            lockedCid = null
            // 因 rec.conversationId 固定的场景也避免反复锁回已删除 id
            rec.conversationId = null
            resumeOnce()
            return
          }
        }
        await sleep(2000)
      }
      if (!cancelled) {
        setRecoverState((s) => (s ? { ...s, timedOut: true } : s))
      }
    })()
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 首问：挂载时自动触发一次（仅新会话且 URL 带 q；恢复态跳过，不重复发起流）
  useEffect(() => {
    if (startedRef.current) return
    startedRef.current = true
    if (recoverState || decideRecovery(readInflight(window.sessionStorage), Date.now()).kind !== 'none') return
    if (shouldAutoSubmit(false, isNew, initRef.current?.q ?? '')) {
      // M-017：发起流之前先把地址栏的 q/docs/deep/force 清掉，
      // 避免检索阶段（秒级窗口）刷新页面重放问题、重复创建会话
      navigate('/chat/new', { replace: true })
      runTurn(initRef.current!.q)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // M-016：组件卸载时中断在途流（页面刷新卸载保留恢复记录，SPA 主动离开页面清除）
  useEffect(() => {
    return () => {
      streamGenRef.current++
      abortRef.current?.abort()
      clientRef.current?.abort()
      if (!pageUnloadingRef.current) clearInflight(window.sessionStorage)
    }
  }, [])

  // M-016：路由会话 id 变化（外部切会话）时中止旧流；
  // 自身首问被后端 navigate(replace) 到新建 cid 属同一流，不误 abort
  useEffect(() => {
    const prev = prevIdRef.current
    prevIdRef.current = id
    if (prev === undefined || prev === id) return
    const own = ownConversationRef.current
    if (prev === 'new' && own && id === own) return
    abortFlow()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id])

  /* ---------------- 操作 ---------------- */

  const submit = () => {
    const q = input.trim()
    if (!q || streamingRef.current) return
    setInput('')
    runTurn(q)
  }

  const stop = () => {
    abortFlow()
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
            {turns.length === 0 && !streaming && !recoverState && (
              <div
                className="chat-empty"
                style={{ textAlign: 'center', padding: '56px 16px' }}
              >
                <h2 style={{ fontSize: 20, color: 'var(--ink-1, #1e2b29)' }}>向知识库提问</h2>
                <p style={{ marginTop: 8, fontSize: 13, color: 'var(--ink-4, #6b7a76)' }}>
                  答案将附原文页码与段落依据；未检索到依据时会直接说明。
                </p>
                <div
                  style={{
                    display: 'flex',
                    gap: 8,
                    flexWrap: 'wrap',
                    justifyContent: 'center',
                    marginTop: 16,
                  }}
                >
                  {SUGGESTED_QUESTIONS.map((s) => (
                    <button
                      key={s}
                      type="button"
                      className="pill gray"
                      style={{ cursor: 'pointer', border: '1px solid var(--line, #ddd)' }}
                      onClick={() => setInput(s)}
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            )}
            {recoverState && turns.length === 0 && (
              <>
                <div className="msg-user">
                  <div className="bubble">{recoverState.q}</div>
                </div>
                <div className="msg-ai">
                  <div className="msg-refusal">
                    <Sparkles size={17} />
                    <div>
                      <b>{recoverState.timedOut ? '会话尚未创建完成' : '正在生成中'}</b>
                      <span>
                        {recoverState.timedOut
                          ? '尚未在会话列表中找到本次提问，可稍后刷新或重新提问。'
                          : '正在恢复会话…'}
                      </span>
                    </div>
                  </div>
                </div>
              </>
            )}
            {turns.map((turn) => (
              <div key={turn.index}>
                <div className="msg-user">
                  <div className="bubble">
                    {turn.question}
                    <div className="bt">
                      <span>{describeTurnScope(turn, scopeSnapshotRef.current.get(turn.index))}</span>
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
                        <b>{turn.fromHistory && !turn.answer ? '回答未完成或已中断' : '问答服务暂时不可用'}</b>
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
                          <span>{refusedByLabel(turn.verification.refused_by)}</span>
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

                  {(turn.status !== 'error' || (turn.fromHistory && !turn.answer)) &&
                    (store.streamDone || turn.verification || turn.fromHistory) && (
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
                        <ThumbsDown size={13} />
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
            placeholder={
              turns.length === 0
                ? '输入你的第一个问题…'
                : '继续追问，例如：按你的建议，把 3.2.1 改写一遍'
            }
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
              aria-pressed={deep}
              onClick={() => setDeep((v) => !v)}
            >
              <span className="sw">
                {deep && <Check size={9} />}
              </span>
              深度检索
            </button>
            <button
              type="button"
              className={`cmp-tool${forceCite ? ' on' : ''}`}
              aria-pressed={forceCite}
              onClick={() => setForceCite((v) => !v)}
            >
              <span className="sw">
                {forceCite && <Check size={9} />}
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
