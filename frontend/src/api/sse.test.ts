import { describe, expect, it } from 'vitest'
import { normalizeCrLf, parseFrame, extractFrames } from './sse'

describe('normalizeCrLf（CRLF 归一化）', () => {
  it('把 CRLF 与单独 CR 统一为 LF', () => {
    expect(normalizeCrLf('a\r\nb\rc\r\n')).toBe('a\nb\nc\n')
  })
})

describe('parseFrame（单帧解析）', () => {
  it('解析 event 与 JSON data', () => {
    const frame = parseFrame('event: progress\ndata: {"stage": "chunking", "progress": 42}')
    expect(frame?.event).toBe('progress')
    expect(frame?.data).toEqual({ stage: 'chunking', progress: 42 })
  })

  it('纯文本 data 保持字符串，缺省事件为 message', () => {
    const frame = parseFrame('data: 增量片段')
    expect(frame?.event).toBe('message')
    expect(frame?.data).toBe('增量片段')
  })

  it('空白帧返回 null', () => {
    expect(parseFrame('   ')).toBeNull()
  })
})

describe('extractFrames（切帧）', () => {
  it('CRLF 分隔也能先归一化再切出完整帧', () => {
    const raw =
      'event: stage\r\ndata: {"stage": "parse"}\r\n\r\n' +
      'event: progress\r\ndata: {"progress": 10}\r\n\r\n'
    const { frames, rest } = extractFrames(raw)
    expect(frames).toHaveLength(2)
    expect(rest).toBe('')
    expect(frames[1].data).toEqual({ progress: 10 })
  })

  it('粘包：同一缓冲内多帧连续切出', () => {
    const raw = 'event: a\ndata: {"n":1}\n\nevent: b\ndata: {"n":2}\n\n'
    const { frames, rest } = extractFrames(raw)
    expect(frames.map((f) => f.event)).toEqual(['a', 'b'])
    expect(rest).toBe('')
  })

  it('半帧留在 rest，下一块拼齐后再解析', () => {
    const first = 'event: progress\ndata: {"progress": 30}\n\n'
    const half = 'event: done\ndata: {"doc_id": "d1"}'
    const { frames, rest } = extractFrames(first + half)
    expect(frames).toHaveLength(1)
    expect(rest).toContain('done')
    const second = extractFrames(rest + '\n\n')
    expect(second.frames[0].event).toBe('done')
    expect(second.frames[0].data).toEqual({ doc_id: 'd1' })
  })
})
