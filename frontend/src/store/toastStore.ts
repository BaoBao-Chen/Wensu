import { create } from 'zustand'

/** 全局瞬时反馈（只用于"操作结果 1~3 秒"的提示；解析失败等长流程仍走任务卡） */
export type ToastKind = 'ok' | 'warn' | 'error'

export interface ToastItem {
  id: number
  kind: ToastKind
  text: string
}

interface ToastState {
  items: ToastItem[]
  push: (text: string, kind?: ToastKind) => void
  dismiss: (id: number) => void
}

let seq = 0

export const useToastStore = create<ToastState>((set) => ({
  items: [],
  push: (text, kind = 'ok') => {
    const id = ++seq
    set((s) => ({ items: [...s.items, { id, kind, text }] }))
    window.setTimeout(() => {
      set((s) => ({ items: s.items.filter((t) => t.id !== id) }))
    }, 2600)
  },
  dismiss: (id) => set((s) => ({ items: s.items.filter((t) => t.id !== id) })),
}))

/** 组件外调用：toast('已复制') */
export function toast(text: string, kind: ToastKind = 'ok'): void {
  useToastStore.getState().push(text, kind)
}