import { describe, expect, it } from 'vitest'
import { upsertSteps } from './steps'
import type { RetrievalStep } from '@/api/types'

const stage1: RetrievalStep[] = [
  { id: 'intent', label: '解析问题意图', detail: '', elapsed_ms: 200, status: 'done' },
  { id: 'recall', label: '全文向量检索', detail: '', elapsed_ms: 600, status: 'done' },
  { id: 'crosscheck', label: '交叉验证', detail: '', elapsed_ms: null, status: 'done' },
  { id: 'compose', label: '生成答案', detail: '', elapsed_ms: null, status: 'done' },
]

const stage2: RetrievalStep[] = [
  { id: 'intent', label: '解析问题意图', detail: '', elapsed_ms: 200, status: 'done' },
  { id: 'recall', label: '全文向量检索', detail: '', elapsed_ms: 600, status: 'done' },
  { id: 'crosscheck', label: '交叉验证', detail: '', elapsed_ms: 1600, status: 'done' },
  { id: 'compose', label: '生成答案', detail: '', elapsed_ms: 200, status: 'done' },
]

describe('upsertSteps（两段式回填，按 id 合并）', () => {
  it('同 id 只保留一行，后帧覆盖先帧耗时', () => {
    const merged = upsertSteps(stage1, stage2)
    expect(merged.map((s) => s.id)).toEqual(['intent', 'recall', 'crosscheck', 'compose'])
    const byId = Object.fromEntries(merged.map((s) => [s.id, s]))
    expect(byId['crosscheck'].elapsed_ms).toBe(1600)
    expect(byId['compose'].elapsed_ms).toBe(200)
  })

  it('第一段的 null 耗时被第二段实测值覆盖，不留占位', () => {
    const [first, second] = [stage1, stage2]
    const merged = upsertSteps(first, second)
    const postGen = merged.filter((s) => ['crosscheck', 'compose'].includes(s.id))
    expect(postGen.every((s) => s.elapsed_ms != null)).toBe(true)
  })

  it('保留先帧顺序，后帧新 id 追加到末尾', () => {
    const merged = upsertSteps(stage1, [
      ...stage2,
      { id: 'conflict', label: '冲突判定', detail: '', elapsed_ms: 300, status: 'done' },
    ])
    expect(merged.map((s) => s.id)).toEqual([
      'intent',
      'recall',
      'crosscheck',
      'compose',
      'conflict',
    ])
  })

  it('后帧缺字段时不清除先帧已有字段', () => {
    const merged = upsertSteps(stage1, [
      { id: 'crosscheck', elapsed_ms: 1600, status: 'done' } as RetrievalStep,
    ])
    const byId = Object.fromEntries(merged.map((s) => [s.id, s]))
    expect(byId['crosscheck'].label).toBe('交叉验证')
    expect(byId['crosscheck'].elapsed_ms).toBe(1600)
  })
})
