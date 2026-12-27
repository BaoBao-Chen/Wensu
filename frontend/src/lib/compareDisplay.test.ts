import { describe, it, expect } from 'vitest'
import {
  shortDocName,
  alignInterpretation,
  splitRichText,
  splitConclusion,
} from './compareDisplay'

describe('shortDocName', () => {
  it('去掉 pdf 扩展名保留标题作者', () => {
    expect(shortDocName('大学生恋爱原因的心理学分析_傅佐东.pdf')).toBe('大学生恋爱原因的心理学分析_傅佐东')
  })
  it('大小写扩展名都去掉', () => {
    expect(shortDocName('报告.DOCX')).toBe('报告')
  })
  it('无扩展名原样', () => {
    expect(shortDocName('纯标题')).toBe('纯标题')
  })
  it('空串安全', () => {
    expect(shortDocName('')).toBe('')
  })
})

describe('alignInterpretation', () => {
  it('null 返回 none', () => {
    expect(alignInterpretation(null).tone).toBe('none')
  })
  it('低对齐互补', () => {
    expect(alignInterpretation(0.02).tone).toBe('low')
  })
  it('中对齐', () => {
    expect(alignInterpretation(0.5).tone).toBe('mid')
    expect(alignInterpretation(0.5).label).toContain('部分对齐')
  })
  it('高对齐互证', () => {
    expect(alignInterpretation(0.85).tone).toBe('high')
  })
  it('边界 40% 归 mid', () => {
    expect(alignInterpretation(0.4).tone).toBe('mid')
  })
})

describe('splitRichText', () => {
  it('拆分文档与来源标记', () => {
    const segs = splitRichText('《A.pdf》与《B.pdf》方法不同[来源 1]。')
    expect(segs.map((s) => s.type)).toEqual(['doc', 'text', 'doc', 'text', 'src', 'text'])
    const doc = segs[0]
    expect(doc.type === 'doc' && doc.short).toBe('A')
    const src = segs[4]
    expect(src.type === 'src' && src.value).toBe('1')
  })
  it('纯文本单段', () => {
    expect(splitRichText('普通结论')).toEqual([{ type: 'text', value: '普通结论' }])
  })
  it('空串返回空数组', () => {
    expect(splitRichText('')).toEqual([])
  })
})

describe('splitConclusion', () => {
  it('按句号切段', () => {
    expect(splitConclusion('第一句。第二句。')).toEqual(['第一句。', '第二句。'])
  })
  it('换行切段', () => {
    expect(splitConclusion('a\nb')).toEqual(['a', 'b'])
  })
  it('空串空数组', () => {
    expect(splitConclusion('')).toEqual([])
  })
})