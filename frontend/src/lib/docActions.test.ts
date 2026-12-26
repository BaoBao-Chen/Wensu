import { describe, expect, it } from 'vitest'
import { armDelete, canConfirmDelete, clearDelete, DELETE_ARM_TTL } from './docActions'

describe('删除确认（两步扣动）', () => {
  it('武装后 TTL 内可确认，超时后失效', () => {
    const t = 1000
    const arm = armDelete('d1', t)
    expect(canConfirmDelete(arm, 'd1', t + 100, DELETE_ARM_TTL)).toBe(true)
    expect(canConfirmDelete(arm, 'd1', t + DELETE_ARM_TTL + 1, DELETE_ARM_TTL)).toBe(false)
  })

  it('其他文档不在确认窗口内', () => {
    const arm = armDelete('d1', 1000)
    expect(canConfirmDelete(arm, 'd2', 1001)).toBe(false)
  })

  it('clearDelete 复位武装状态', () => {
    expect(clearDelete().docId).toBeNull()
    expect(clearDelete().armedAt).toBeNull()
  })
})
