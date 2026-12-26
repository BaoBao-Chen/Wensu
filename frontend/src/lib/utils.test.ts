import { describe, expect, it } from 'vitest'
import { cn, formatRelativeTime } from './utils'

describe('cn', () => {
  it('合并类名并去重冲突的 tailwind 类', () => {
    expect(cn('a', 'b')).toBe('a b')
    expect(cn('px-2', 'px-4')).toBe('px-4')
  })
})

describe('formatRelativeTime', () => {
  it('缺失或非法时间返回占位，不编造相对时间', () => {
    expect(formatRelativeTime(null)).toBe('—')
    expect(formatRelativeTime('')).toBe('—')
    expect(formatRelativeTime('not-an-iso')).toBe('—')
  })
})
