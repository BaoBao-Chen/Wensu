import { describe, expect, it } from 'vitest'
import { buildHomeStatCards, formatStatNumber, HOME_HERO_LINES } from './homeStats'

describe('首页统计卡数据组装', () => {
  it('千分位格式化：3,519 / 1,319 / 0', () => {
    expect(formatStatNumber(3519)).toBe('3,519')
    expect(formatStatNumber(1319)).toBe('1,319')
    expect(formatStatNumber(0)).toBe('0')
  })

  it('空值与非法值回退 null，不编造数字', () => {
    expect(formatStatNumber(null)).toBeNull()
    expect(formatStatNumber(undefined)).toBeNull()
    expect(formatStatNumber(NaN)).toBeNull()
    expect(formatStatNumber(Number.POSITIVE_INFINITY)).toBeNull()
  })

  it('按固定顺序返回四张卡，标签与数值一一对应', () => {
    const cards = buildHomeStatCards(
      {
        documents: 32,
        chapters: 1319,
        chunks: 3519,
        unsupported_claims: 0,
        citation_coverage: null,
        recent_documents: [],
      },
      false,
    )
    expect(cards.map((c) => c.id)).toEqual(['documents', 'chapters', 'chunks', 'unsupported'])
    expect(cards.map((c) => c.label)).toEqual(['篇文档', '个章节', '向量片段', '无依据陈述'])
    expect(cards.map((c) => c.value)).toEqual(['32', '1,319', '3,519', '0'])
    expect(cards.every((c) => c.loading === false)).toBe(true)
  })

  it('stats 缺失时数值为 null，loading 原样透传', () => {
    const cards = buildHomeStatCards(undefined, true)
    expect(cards).toHaveLength(4)
    expect(cards.every((c) => c.value === null)).toBe(true)
    expect(cards.every((c) => c.loading === true)).toBe(true)
  })
})

describe('首页 hero 标题词组分组', () => {
  it('共两行，词组均非空', () => {
    expect(HOME_HERO_LINES).toHaveLength(2)
    for (const line of HOME_HERO_LINES) {
      expect(line.phrases.length).toBeGreaterThan(0)
      for (const p of line.phrases) expect(p.text.trim().length).toBeGreaterThan(0)
    }
  })

  it('第二行仅「有据可查」为橙色强调，文案保持不变', () => {
    const second = HOME_HERO_LINES[1]
    const accent = second.phrases.filter((p) => p.accent)
    expect(accent).toHaveLength(1)
    expect(accent[0].text).toBe('有据可查')
    expect(second.phrases.map((p) => p.text).join('')).toBe('每一句回答都有据可查。')
    expect(HOME_HERO_LINES[0].phrases.map((p) => p.text).join('')).toBe('把整本毕设交给文溯，')
  })
})
