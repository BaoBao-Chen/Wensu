import { describe, expect, it } from 'vitest'
import {
  createJobState,
  reduceJobEvent,
  resetForRetry,
  stageLabel,
  clampProgress,
} from './uploadJob'

const frame = (event: string, data: unknown) => ({ event, data })

describe('reduceJobEvent（上传 / 解析任务状态机）', () => {
  it('progress 帧更新阶段与进度', () => {
    let state = createJobState('j1', '论文.pdf')
    state = reduceJobEvent(state, frame('progress', { stage: 'chunking', progress: 42 }))
    expect(state.stage).toBe('chunking')
    expect(state.progress).toBe(42)
    expect(state.phase).toBe('running')
  })

  it('done 帧置为完成并补齐进度与文档 id', () => {
    let state = createJobState('j1', '论文.pdf')
    state = reduceJobEvent(state, frame('done', { doc_id: 'd1' }))
    expect(state.phase).toBe('done')
    expect(state.progress).toBe(100)
    expect(state.docId).toBe('d1')
  })

  it('error 帧标记失败并保留错误信息', () => {
    let state = createJobState('j1', '论文.pdf')
    state = reduceJobEvent(state, frame('error', { error: '解析超时' }))
    expect(state.phase).toBe('failed')
    expect(state.error).toBe('解析超时')
  })

  it('失败后进度帧不覆盖为成功', () => {
    let state = createJobState('j1', '论文.pdf')
    state = reduceJobEvent(state, frame('error', { error: 'x' }))
    state = reduceJobEvent(state, frame('progress', { progress: 80 }))
    expect(state.phase).toBe('failed')
  })

  it('resetForRetry 回到运行态并清空失败信息', () => {
    let state = createJobState('j1', '论文.pdf')
    state = reduceJobEvent(state, frame('error', { error: 'x' }))
    const retry = resetForRetry(state)
    expect(retry.phase).toBe('running')
    expect(retry.progress).toBe(0)
    expect(retry.error).toBeNull()
  })
})

describe('stageLabel / clampProgress（展示辅助）', () => {
  it('阶段名映射中文，未知阶段原样返回，空阶段给占位文案', () => {
    expect(stageLabel('embedding')).toBe('向量化')
    expect(stageLabel('custom_x')).toBe('custom_x')
    expect(stageLabel(null)).toBe('处理中')
  })

  it('进度钳制到 0–100，空值归零', () => {
    expect(clampProgress(140)).toBe(100)
    expect(clampProgress(-5)).toBe(0)
    expect(clampProgress(null)).toBe(0)
  })
})
