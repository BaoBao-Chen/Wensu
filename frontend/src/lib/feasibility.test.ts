import { describe, expect, it } from 'vitest'
import { ApiError } from '@/api/http'
import type { FeasibilityResult } from '@/api/types'
import {
  canProceedDetail,
  describeFeasibilityError,
  degradedNoteText,
  FEASIBILITY_SIGNAL_LABELS,
  formatSignalValue,
} from './feasibility'

const makeResult = (feasible: boolean): FeasibilityResult => ({
  feasible,
  score: feasible ? 0.7988 : 0.3171,
  threshold: 0.55,
  reason: feasible ? '两篇同属思想政治教育，可以对比。' : '两篇分别属于心理学与机械工程，不具备可比性。',
  components: { topic_cosine: 0.93, discipline_match: 1, term_overlap: 0.17 },
  degraded: false,
})

describe('canProceedDetail（预检通过才发详情请求）', () => {
  it('预检未过（feasible=false）时不请求详情', () => {
    expect(canProceedDetail(makeResult(false), false)).toBe(false)
  })

  it('预检通过或用户强制查看时放行', () => {
    expect(canProceedDetail(makeResult(true), false)).toBe(true)
    expect(canProceedDetail(makeResult(false), true)).toBe(true)
  })

  it('尚未返回预检结论时不放行', () => {
    expect(canProceedDetail(null, false)).toBe(false)
  })
})

describe('describeFeasibilityError（400 / 404 / 网络异常文案）', () => {
  it('400 映射为参数不合法提示', () => {
    const err = describeFeasibilityError(new ApiError('两篇文档 id 相同，无需比较', 400))
    expect(err.title).toContain('参数不合法')
    expect(err.message).toBe('两篇文档 id 相同，无需比较')
  })

  it('404 映射为文档不存在提示', () => {
    const err = describeFeasibilityError(new ApiError('文档不存在: abcd1234', 404))
    expect(err.title).toContain('不存在')
    expect(err.message).toContain('abcd1234')
  })

  it('网络异常（status=0）给可读提示，不弹裸 JSON', () => {
    const err = describeFeasibilityError(new ApiError('网络请求失败', 0))
    expect(err.message).toContain('网络请求异常')
  })

  it('未知错误回退到兜底文案', () => {
    const err = describeFeasibilityError(new Error('boom'))
    expect(err.title).toBeTruthy()
    expect(err.message).toBe('boom')
  })
})

describe('degraded 与信号格式化', () => {
  it('degraded=true 时给出归一化说明，否则不展示', () => {
    expect(degradedNoteText(true)).toBe('部分信号缺失，已按可用信号归一化')
    expect(degradedNoteText(false)).toBeNull()
  })

  it('信号值保留 4 位小数，缺失信号显示 —', () => {
    expect(formatSignalValue(null)).toBe('—')
    expect(formatSignalValue(0.63)).toBe('0.6300')
    expect(formatSignalValue(1)).toBe('1.0000')
  })

  it('三信号标签齐全', () => {
    expect(Object.keys(FEASIBILITY_SIGNAL_LABELS)).toEqual([
      'topic_cosine',
      'discipline_match',
      'term_overlap',
    ])
  })
})
