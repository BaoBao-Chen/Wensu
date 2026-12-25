import { create } from 'zustand'
import type { Citation, RetrievalStep, Verification } from '@/api/types'
import { upsertSteps } from '@/lib/steps'

/**
 * Zustand 只承载 UI 态（当前会话、流式缓冲区、步骤状态、溯源面板开合、选中文档）。
 * 服务端数据一律走 TanStack Query，不放这里。
 */
interface ChatUiState {
  conversationId: string | null
  question: string
  /** 流式答案缓冲区（按帧追加） */
  answer: string
  steps: RetrievalStep[]
  citations: Citation[]
  verification: Verification | null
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

  setQuestion: (q: string) => void
  setConversationId: (id: string | null) => void
  appendAnswer: (chunk: string) => void
  setSteps: (steps: RetrievalStep[]) => void
  /** 按 id 合并后续 steps 帧（两段式回填，同 id 覆盖更新） */
  upsertSteps: (steps: RetrievalStep[]) => void
  setCitations: (citations: Citation[]) => void
  setVerification: (v: Verification) => void
  setStreaming: (v: boolean) => void
  setStreamDone: (v: boolean) => void
  setRefused: (v: boolean | null) => void
  setError: (v: string | null) => void
  setSourcePanelOpen: (open: boolean) => void
  setActiveCite: (n: number | null) => void
  selectDoc: (id: string | null) => void
  setExportOpen: (open: boolean) => void
  resetConversation: () => void
}

export const useUiStore = create<ChatUiState>((set) => ({
  conversationId: 'conv_01',
  question: '',
  answer: '',
  steps: [],
  citations: [],
  verification: null,
  streamDone: false,
  streaming: false,
  refused: null,
  error: null,

  sourcePanelOpen: true,
  activeCite: null,
  selectedDocId: 'doc_01',
  exportOpen: false,

  setQuestion: (question) => set({ question }),
  setConversationId: (conversationId) => set({ conversationId }),
  appendAnswer: (chunk) => set((s) => ({ answer: s.answer + chunk })),
  setSteps: (steps) => set({ steps }),
  upsertSteps: (incoming) => set((s) => ({ steps: upsertSteps(s.steps, incoming) })),
  setCitations: (citations) => set({ citations }),
  setVerification: (verification) => set({ verification }),
  setStreaming: (streaming) => set({ streaming }),
  setStreamDone: (streamDone) => set({ streamDone }),
  setRefused: (refused) => set({ refused }),
  setError: (error) => set({ error }),
  setSourcePanelOpen: (sourcePanelOpen) => set({ sourcePanelOpen }),
  setActiveCite: (activeCite) => set({ activeCite }),
  selectDoc: (selectedDocId) => set({ selectedDocId }),
  setExportOpen: (exportOpen) => set({ exportOpen }),

  resetConversation: () =>
    set({
      conversationId: null,
      question: '',
      answer: '',
      steps: [],
      citations: [],
      verification: null,
      streamDone: false,
      streaming: false,
      refused: null,
      error: null,
      activeCite: null,
    }),
}))
