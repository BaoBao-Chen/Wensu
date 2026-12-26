import { describe, expect, it } from 'vitest'
import { isOcrBranch, ocrButtonState, shouldReuseExisting } from './ocr'

const base = { hasCache: false, cloudAvailable: true, cloudReason: '' }

describe('ocrButtonState（OCR 卡片状态机）', () => {
  it('indexed → 无 OCR 动作', () => {
    const s = ocrButtonState({ ...base, status: 'indexed' })
    expect(s.action).toBe('none')
    expect(s.disabled).toBe(false)
  })

  it('ocr_running → 进度中，按钮禁用', () => {
    const s = ocrButtonState({ ...base, status: 'ocr_running' })
    expect(s.action).toBe('running')
    expect(s.disabled).toBe(true)
    expect(s.label).toBe('解析中')
  })

  it('needs_ocr 云端可用：可触发，无缓存时显示「开始解析」', () => {
    const s = ocrButtonState({ ...base, status: 'needs_ocr' })
    expect(s.action).toBe('trigger')
    expect(s.disabled).toBe(false)
    expect(s.label).toBe('开始解析')
  })

  it('needs_ocr 已有离线缓存：按钮显示「离线缓存解析」', () => {
    const s = ocrButtonState({ ...base, status: 'needs_ocr', hasCache: true })
    expect(s.action).toBe('trigger')
    expect(s.disabled).toBe(false)
    expect(s.label).toBe('离线缓存解析')
    expect(s.hint).toContain('离线')
  })

  it('needs_ocr 云端不可用且无缓存：置灰并给中文原因', () => {
    const s = ocrButtonState({
      ...base,
      status: 'needs_ocr',
      cloudAvailable: false,
      cloudReason: '云端 OCR 连接失败（Timeout），请检查网络后重试',
    })
    expect(s.action).toBe('trigger')
    expect(s.disabled).toBe(true)
    expect(s.hint).toContain('连接失败')
  })

  it('needs_ocr 云端不可用但有离线缓存：仍可直接问答，不禁用', () => {
    const s = ocrButtonState({
      ...base,
      status: 'needs_ocr',
      hasCache: true,
      cloudAvailable: false,
      cloudReason: '未配置云端 OCR 密钥',
    })
    expect(s.disabled).toBe(false)
    expect(s.hint).toContain('可直接问答')
  })

  it('ocr_failed 云端不可用且无缓存：重试置灰', () => {
    const s = ocrButtonState({
      ...base,
      status: 'ocr_failed',
      cloudAvailable: false,
      cloudReason: '云端 OCR 连接失败（ConnectionError），请检查网络后重试',
    })
    expect(s.action).toBe('retry')
    expect(s.disabled).toBe(true)
  })

  it('ocr_failed 有离线缓存：可重试并提示缓存', () => {
    const s = ocrButtonState({ ...base, status: 'ocr_failed', hasCache: true })
    expect(s.action).toBe('retry')
    expect(s.disabled).toBe(false)
  })

  it('云端状态未知（null）按乐观处理，不禁用', () => {
    const s = ocrButtonState({ ...base, status: 'needs_ocr', cloudAvailable: null })
    expect(s.disabled).toBe(false)
  })

  it('其他上传解析状态不进入 OCR 分支', () => {
    expect(ocrButtonState({ ...base, status: 'parsing' }).action).toBe('none')
    expect(isOcrBranch('parsing')).toBe(false)
    expect(isOcrBranch('needs_ocr')).toBe(true)
    expect(isOcrBranch('ocr_running')).toBe(true)
    expect(isOcrBranch('ocr_failed')).toBe(true)
  })
})

describe('幂等保护 shouldReuseExisting', () => {
  it('已有进行中任务时复用句柄，不再发起第二个触发', () => {
    expect(shouldReuseExisting('ocr_running', 'ocrjob_123')).toBe(true)
    expect(shouldReuseExisting('ocr_running', null)).toBe(false)
    expect(shouldReuseExisting('needs_ocr', 'ocrjob_123')).toBe(false)
  })

  it('点一次只起一个 job：running 态重复触发判定为复用', () => {
    // 同一文档已挂 ocrjob_123，第二次点击必须命中复用分支，不创建新 job
    const first = shouldReuseExisting('ocr_running', 'ocrjob_123')
    const second = shouldReuseExisting('ocr_running', 'ocrjob_123')
    expect(first).toBe(true)
    expect(second).toBe(true)
  })
})
