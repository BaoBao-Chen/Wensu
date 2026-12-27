import { describe, expect, it } from 'vitest'
import { shortDocName, shouldClampSnippet } from './chatSnippet'

describe('shortDocName（去扩展名短名）', () => {
  it('剥离小写 .pdf 扩展名', () => {
    expect(shortDocName('沙滩排球与女大学生体育参与研究.pdf')).toBe('沙滩排球与女大学生体育参与研究')
  })

  it('不区分大小写剥离 .PDF / .Docx / .DOC / .md / .txt', () => {
    expect(shortDocName('A.PDF')).toBe('A')
    expect(shortDocName('B.Docx')).toBe('B')
    expect(shortDocName('C.DOC')).toBe('C')
    expect(shortDocName('D.md')).toBe('D')
    expect(shortDocName('E.txt')).toBe('E')
  })

  it('无扩展名时原样返回', () => {
    expect(shortDocName('主文档')).toBe('主文档')
  })

  it('只剥离最后一段扩展名，文件名中间的点保留', () => {
    expect(shortDocName('论文_终稿_v2.3.pdf')).toBe('论文_终稿_v2.3')
    expect(shortDocName('report.2024.docx')).toBe('report.2024')
  })

  it('空值 / 纯空白返回空串，由调用方兜底未命名文档', () => {
    expect(shortDocName(null)).toBe('')
    expect(shortDocName(undefined)).toBe('')
    expect(shortDocName('   ')).toBe('')
    expect(shortDocName('')).toBe('')
  })

  it('去除首尾空白后再剥离扩展名', () => {
    expect(shortDocName('  开题报告.pdf  ')).toBe('开题报告')
  })
})

describe('shouldClampSnippet（片段是否需要折叠）', () => {
  it('短片段 / 空值返回 false，不渲染展开按钮', () => {
    expect(shouldClampSnippet('')).toBe(false)
    expect(shouldClampSnippet('   ')).toBe(false)
    expect(shouldClampSnippet(null)).toBe(false)
    expect(shouldClampSnippet(undefined)).toBe(false)
    expect(shouldClampSnippet('解析层独立部署，可水平扩展。')).toBe(false)
  })

  it('超过默认 90 字阈值返回 true', () => {
    const long = '一'.repeat(91)
    expect(shouldClampSnippet(long)).toBe(true)
  })

  it('阈值边界：恰好 90 字不折叠，91 字折叠', () => {
    expect(shouldClampSnippet('二'.repeat(90))).toBe(false)
    expect(shouldClampSnippet('二'.repeat(91))).toBe(true)
  })

  it('首尾空白不计入长度判断', () => {
    const padded = `   ${'三'.repeat(91)}   `
    expect(shouldClampSnippet(padded)).toBe(true)
  })

  it('支持自定义阈值', () => {
    expect(shouldClampSnippet('短文本', 5)).toBe(false)
    expect(shouldClampSnippet('长度为七个字的文本', 5)).toBe(true)
  })
})
