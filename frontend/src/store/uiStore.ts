import { create } from 'zustand'
import type {
  ChatTurn,
  Citation,
  RetrievalInfo,
  RetrievalStep,
  Verification,
} from '@/api/types'
import { upsertSteps } from '@/lib/steps'

/**
 * Zustand 只承载 UI 态（当前会话、多轮 turns、溯源面板开合、选中文档、跨页选择）。
 * 服务端数据一律走 TanStack Query，不放这里。
 *
 * 多轮模型（C-02 / Y-01 共用）：``turns`` 是唯一事实来源；
 * ``answer/steps/citations/verification/retrieval`` 这五个顶层字段是
 * "当前正在流式的那一轮"的镜像，供只读组件按老签名取值，不产生第二份状态。
 */
interface ChatUiState {
  conversationId: string | null
  /** 首页输入的首问（未提交时） */
  question: string
  /** 多轮问答：每轮一问一答 + 检索证据 */
  turns: ChatTurn[]

  // —— 当前轮镜像（随 turns 同步更新，勿单独写）——
  answer: string
  steps: RetrievalStep[]
  citations: Citation[]
  verification: Verification | null
  retrieval: RetrievalInfo | null

  streamDone: boolean
  streaming: boolean
  /** 拒答 / 空证据态：null = 尚未判定，true = 无依据拒答 */
  refused: boolean | null
  /** 流式 / 接口错误信息；null = 无错误 */
  error: string | null

  sourcePanelOpen: boolean
  activeCite: number | null
  selectedDocId: string | null
  exportOpen: boolean
  /** 导出弹窗预填（历史页勾选后打开弹窗时带过来） */
  exportPrefill: { scope: 'current' | 'selected' | 'all'; ids: string[] } | null
  /** 文档库「加入对比」的跨页选择 */
  compareDocIds: string[]

  setQuestion: (q: string) => void
  setConversationId: (id: string | null) => void

  /** 开启新一轮：写入 question 与空缓冲，返回该轮下标 */
  startTurn: (question: string) => number
  appendAnswer: (chunk: string) => void
  setSteps: (steps: RetrievalStep[]) => void
  /** 按 id 合并后续 steps 帧（两段式回填，同 id 覆盖更新） */
  upsertSteps: (steps: RetrievalStep[]) => void
  setCitations: (citations: Citation[]) => void
  setVerification: (v: Verification) => void
  setRetrieval: (info: RetrievalInfo) => void
  /** 结束当前轮：写状态与错误信息 */
  finishTurn: (status: ChatTurn['status'], error?: string | null) => void
  setMessageId: (messageId: string | null) => void
  setTurnFeedback: (index: number, feedback: number) => void
  /** 清空当前轮缓冲（重新生成前调用） */
  clearCurrentTurn: () => void

  /** 历史回填：整体替换 turns */
  loadTurns: (turns: ChatTurn[]) => void
  setStreaming: (v: boolean) => void
  setStreamDone: (v: boolean) => void
  setRefused: (v: boolean | null) => void
  setError: (v: string | null) => void
  setSourcePanelOpen: (open: boolean) => void
  setActiveCite: (n: number | null) => void
  selectDoc: (id: string | null) => void
  setExportOpen: (open: boolean) => void
  setExportPrefill: (prefill: { scope: 'current' | 'selected' | 'all'; ids: string[] } | null) => void
  setCompareDocIds: (ids: string[]) => void
  addToCompare: (id: string) => void
  removeFromCompare: (id: string) => void
  clearCompare: () => void
  resetConversation: () => void
}

export const MAX_COMPARE_DOCS = 4

const EXPORT_PREFILL_STORAGE_KEY = 'wensu_export_prefill'
type ExportPrefillValue = { scope: 'current' | 'selected' | 'all'; ids: string[] } | null

function readStoredExportPrefill(): ExportPrefillValue {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return null
    const raw = window.sessionStorage.getItem(EXPORT_PREFILL_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as ExportPrefillValue
    if (parsed && (parsed.scope === 'current' || parsed.scope === 'selected' || parsed.scope === 'all') && Array.isArray(parsed.ids)) {
      return { scope: parsed.scope, ids: parsed.ids.filter((x): x is string => typeof x === 'string') }
    }
  } catch {
    // 忽略损坏缓存
  }
  return null
}

function writeStoredExportPrefill(value: ExportPrefillValue): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return
    if (value) window.sessionStorage.setItem(EXPORT_PREFILL_STORAGE_KEY, JSON.stringify(value))
    else window.sessionStorage.removeItem(EXPORT_PREFILL_STORAGE_KEY)
  } catch {
    // 隐私模式禁用存储时静默降级为内存态
  }
}

const EMPTY_TURN_MIRROR = {
  answer: '',
  steps: [] as RetrievalStep[],
  citations: [] as Citation[],
  verification: null as Verification | null,
  retrieval: null as RetrievalInfo | null,
}

/** 只改最后一轮：返回新 turns 数组（不可变更新） */
function patchLast(turns: ChatTurn[], patch: Partial<ChatTurn>): ChatTurn[] {
  if (turns.length === 0) return turns
  const next = turns.slice()
  next[next.length - 1] = { ...next[next.length - 1], ...patch }
  return next
}

export const useUiStore = create<ChatUiState>((set) => ({
  conversationId: null,
  question: '',
  turns: [],
  ...EMPTY_TURN_MIRROR,

  streamDone: false,
  streaming: false,
  refused: null,
  error: null,

  sourcePanelOpen: true,
  activeCite: null,
  selectedDocId: null,
  exportOpen: false,
  exportPrefill: readStoredExportPrefill(),
  compareDocIds: [],

  setQuestion: (question) => set({ question }),
  setConversationId: (conversationId) => set({ conversationId }),

  startTurn: (question) => {
    let index = 0
    set((s) => {
      index = s.turns.length
      const turn: ChatTurn = {
        index,
        question,
        answer: '',
        steps: [],
        citations: [],
        retrieval: null,
        verification: null,
        messageId: null,
        status: 'streaming',
        error: null,
        feedback: 0,
      }
      return {
        turns: [...s.turns, turn],
        answer: '',
        steps: [],
        citations: [],
        verification: null,
        retrieval: null,
        streaming: true,
        streamDone: false,
        refused: null,
        error: null,
        activeCite: null,
      }
    })
    return index
  },

  appendAnswer: (chunk) =>
    set((s) => {
      const last = s.turns[s.turns.length - 1]
      return {
        answer: s.answer + chunk,
        turns: patchLast(s.turns, { answer: (last?.answer ?? '') + chunk }),
      }
    }),

  setSteps: (steps) =>
    set((s) => ({ steps, turns: patchLast(s.turns, { steps }) })),

  upsertSteps: (incoming) =>
    set((s) => {
      const merged = upsertSteps(s.steps, incoming)
      return { steps: merged, turns: patchLast(s.turns, { steps: merged }) }
    }),

  setCitations: (citations) =>
    set((s) => ({ citations, turns: patchLast(s.turns, { citations }) })),

  setVerification: (verification) =>
    set((s) => ({ verification, turns: patchLast(s.turns, { verification }) })),

  setRetrieval: (retrieval) =>
    set((s) => ({ retrieval, turns: patchLast(s.turns, { retrieval }) })),

  finishTurn: (status, error = null) =>
    set((s) => ({
      streaming: false,
      streamDone: true,
      error,
      turns: patchLast(s.turns, { status, error }),
    })),

  setMessageId: (messageId) => set((s) => ({ turns: patchLast(s.turns, { messageId }) })),

  setTurnFeedback: (index, feedback) =>
    set((s) => {
      const next = s.turns.slice()
      if (!next[index]) return {}
      next[index] = { ...next[index], feedback }
      return { turns: next }
    }),

  clearCurrentTurn: () =>
    set((s) => ({
      ...EMPTY_TURN_MIRROR,
      streamDone: false,
      streaming: false,
      refused: null,
      error: null,
      turns: patchLast(s.turns, {
        answer: '',
        steps: [],
        citations: [],
        retrieval: null,
        verification: null,
        messageId: null,
        status: 'streaming',
        error: null,
      }),
    })),

  loadTurns: (turns) =>
    set({
      turns,
      ...EMPTY_TURN_MIRROR,
      streaming: false,
      streamDone: true,
      refused: null,
      error: null,
      activeCite: null,
    }),

  setStreaming: (streaming) => set({ streaming }),
  setStreamDone: (streamDone) => set({ streamDone }),
  setRefused: (refused) => set({ refused }),
  setError: (error) => set({ error }),
  setSourcePanelOpen: (sourcePanelOpen) => set({ sourcePanelOpen }),
  setActiveCite: (activeCite) => set({ activeCite }),
  selectDoc: (selectedDocId) => set({ selectedDocId }),
  setExportOpen: (exportOpen) => set({ exportOpen }),
  setExportPrefill: (exportPrefill) => {
    writeStoredExportPrefill(exportPrefill)
    set({ exportPrefill })
  },
  setCompareDocIds: (ids) =>
    set({ compareDocIds: Array.from(new Set(ids)).slice(0, MAX_COMPARE_DOCS) }),
  addToCompare: (id) =>
    set((s) =>
      s.compareDocIds.includes(id) || s.compareDocIds.length >= MAX_COMPARE_DOCS
        ? s
        : { compareDocIds: [...s.compareDocIds, id] },
    ),
  removeFromCompare: (id) =>
    set((s) => ({ compareDocIds: s.compareDocIds.filter((x) => x !== id) })),
  clearCompare: () => set({ compareDocIds: [] }),

  resetConversation: () =>
    set({
      conversationId: null,
      question: '',
      turns: [],
      ...EMPTY_TURN_MIRROR,
      streamDone: false,
      streaming: false,
      refused: null,
      error: null,
      activeCite: null,
    }),
}))