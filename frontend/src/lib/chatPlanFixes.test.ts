import { describe, expect, it } from 'vitest'
import type { ConversationMessage, Citation } from '@/api/types'
import {
  safeHref,
  refusedByLabel,
  describeTurnScope,
  buildHistoryTurns,
  extractStreamError,
  shouldAutoSubmit,
  parseInflight,
  serializeInflight,
  readInflight,
  writeInflight,
  clearInflight,
  isInflightValid,
  decideRecovery,
  matchRecoveredConversation,
  withConversationId,
  INFLIGHT_STORAGE_KEY,
  type InflightRecord,
  type InflightStore,
} from './chatPlanFixes'

const cite = (doc_id: string): Citation =>
  ({
    index: 1,
    source: 'x',
    text_snippet: 'y',
    score: 1,
    doc_id,
    doc_name: 'd',
    section_id: 's',
    section_title: 't',
    section_path: 'p',
    page_start: 1,
    page_end: 2,
    chunk_id: 'c',
    vector_score: null,
  })

describe('safeHref（M-039 链接协议白名单）', () => {
  it('放行 http/https/mailto 与站内相对路径、锚点', () => {
    expect(safeHref('https://example.com/a')).toBe('https://example.com/a')
    expect(safeHref('http://example.com/a')).toBe('http://example.com/a')
    expect(safeHref('mailto:a@b.com')).toBe('mailto:a@b.com')
    expect(safeHref('/docs/chapter-1')).toBe('/docs/chapter-1')
    expect(safeHref('#section-2')).toBe('#section-2')
    expect(safeHref('?q=1')).toBe('?q=1')
    expect(safeHref('./relative')).toBe('./relative')
    expect(safeHref('../up/down')).toBe('../up/down')
    expect(safeHref('//cdn.example.com/x')).toBe('https://cdn.example.com/x')
  })

  it('拦截 javascript:/data:/vbscript:，含大小写与前导空白/控制字符混淆', () => {
    expect(safeHref('javascript:alert(1)')).toBeNull()
    expect(safeHref('JavaScript:alert(1)')).toBeNull()
    expect(safeHref('  javascript:alert(1)')).toBeNull()
    expect(safeHref('\t\nJAVASCRIPT:alert(1)')).toBeNull()
    expect(safeHref('\x00javascript:alert(1)')).toBeNull()
    expect(safeHref('data:image/svg+xml;base64,xxxx')).toBeNull()
    expect(safeHref('vbscript:msgbox(1)')).toBeNull()
    expect(safeHref('DATA:TEXT/HTML,<b>x</b>')).toBeNull()
  })

  it('空值返回 null，不抛异常', () => {
    expect(safeHref(null)).toBeNull()
    expect(safeHref(undefined)).toBeNull()
    expect(safeHref('')).toBeNull()
    expect(safeHref('   ')).toBeNull()
  })
})

describe('refusedByLabel（M-055 拒答原因中文化）', () => {
  it('已知枚举映射到中文文案', () => {
    expect(refusedByLabel('gate')).toBe('未检索到足够相关的原文依据')
    expect(refusedByLabel('answer')).toBe('生成答案未能通过原文依据校验')
    expect(refusedByLabel('support')).toBe('证据支撑不足')
    expect(refusedByLabel('entity_attr')).toBe('问题涉及的实体与属性在原文中缺少对应依据')
  })

  it('未知枚举兜底且不回显英文原值；none/空 返回空串或兜底', () => {
    expect(refusedByLabel('random_enum')).toBe('证据或答案校验未通过')
    expect(refusedByLabel('none')).toBe('')
    expect(refusedByLabel(null)).toBe('证据或答案校验未通过')
    expect(refusedByLabel('')).toBe('证据或答案校验未通过')
  })
})

describe('describeTurnScope（M-050 文档范围口径）', () => {
  it('有本轮快照时按快照显示已选/全库', () => {
    expect(describeTurnScope({ citations: [] }, ['d1', 'd2'])).toBe('已选 2 篇文档')
    expect(describeTurnScope({ citations: [cite('d1')] }, [])).toBe('全库检索')
  })

  it('历史无快照：按引用去重计数，无引用显示全库检索', () => {
    expect(
      describeTurnScope({ citations: [cite('d1'), cite('d1'), cite('d2')] }, undefined),
    ).toBe('引用 2 篇文档')
    expect(describeTurnScope({ citations: [] }, null)).toBe('全库检索')
  })
})

function msg(partial: Partial<ConversationMessage>): ConversationMessage {
  return {
    id: partial.id ?? 'm1',
    conversation_id: 'c1',
    turn_index: partial.turn_index ?? 0,
    role: partial.role ?? 'user',
    content: partial.content ?? '',
    citations: [],
    retrieval: null,
    verification: null,
    model: null,
    no_context: false,
    latency_ms: null,
    feedback: 0,
    created_at: '',
    ...partial,
  }
}

describe('buildHistoryTurns（M-054 孤儿 user 消息回读）', () => {
  it('正常一问一答配对不变', () => {
    const messages = [
      msg({ id: 'u0', turn_index: 0, role: 'user', content: '问题一' }),
      msg({ id: 'a0', turn_index: 1, role: 'assistant', content: '回答一' }),
      msg({ id: 'u2', turn_index: 2, role: 'user', content: '问题二' }),
      msg({ id: 'a2', turn_index: 3, role: 'assistant', content: '回答二' }),
    ]
    const turns = buildHistoryTurns(messages)
    expect(turns).toHaveLength(2)
    expect(turns[0].question).toBe('问题一')
    expect(turns[0].answer).toBe('回答一')
    expect(turns[1].question).toBe('问题二')
    expect(turns[1].answer).toBe('回答二')
  })

  it('未配对的孤立 user 也生成一条空答案轮次，不丢提问', () => {
    const messages = [
      msg({ id: 'u0', turn_index: 0, role: 'user', content: '问题一' }),
      msg({ id: 'a0', turn_index: 1, role: 'assistant', content: '回答一' }),
      msg({ id: 'u99', turn_index: 99, role: 'user', content: 'ORPHAN_USER_MSG_999' }),
    ]
    const turns = buildHistoryTurns(messages)
    // 3 条消息（2 问 1 答）→ 2 轮：1 个配对轮 + 1 个孤儿提问轮
    expect(turns).toHaveLength(2)
    expect(turns[0].question).toBe('问题一')
    expect(turns[0].answer).toBe('回答一')
    expect(turns[1].question).toBe('ORPHAN_USER_MSG_999')
    expect(turns[1].answer).toBe('')
    expect(turns[1].status).toBe('error')
    expect(turns[1].error).toBe('该次回答未完成或已中断')
  })

  it('没有 user 配对的 assistant 兜底 question 为空', () => {
    const messages = [msg({ id: 'a0', turn_index: 0, role: 'assistant', content: '孤立回答' })]
    const turns = buildHistoryTurns(messages)
    expect(turns).toHaveLength(1)
    expect(turns[0].question).toBe('')
    expect(turns[0].answer).toBe('孤立回答')
  })

  it('两条连续 user 时，先到的 user 作为孤儿轮次保留，后一条配 assistant', () => {
    const messages = [
      msg({ id: 'u0', turn_index: 0, role: 'user', content: '先问的' }),
      msg({ id: 'u1', turn_index: 1, role: 'user', content: '后问的' }),
      msg({ id: 'a1', turn_index: 2, role: 'assistant', content: '回答' }),
    ]
    const turns = buildHistoryTurns(messages)
    expect(turns.map((t) => t.question)).toEqual(['先问的', '后问的'])
    expect(turns[0].status).toBe('error')
    expect(turns[1].answer).toBe('回答')
  })
})

describe('extractStreamError（M-016 错误帧兜底）', () => {  it('字符串原样返回，对象按字段提取', () => {
    expect(extractStreamError('上游模型超时')).toBe('上游模型超时')
    expect(extractStreamError({ message: '网络抖动' })).toBe('网络抖动')
    expect(extractStreamError({ detail: '500 内部错误' })).toBe('500 内部错误')
    expect(extractStreamError({ error: '限流' })).toBe('限流')
  })

  it('null/未知类型返回中文兜底，不抛 TypeError', () => {
    expect(extractStreamError(null)).toBe('回答中断，请稍后重试')
    expect(extractStreamError(undefined)).toBe('回答中断，请稍后重试')
    expect(extractStreamError({ foo: 1 })).toBe('回答中断，请稍后重试')
  })
})

describe('shouldAutoSubmit（M-017 首问防重）', () => {
  it('首次挂载、新会话、带问题才自动提交', () => {
    expect(shouldAutoSubmit(false, true, '请总结第一章')).toBe(true)
  })

  it('已触发过 / 非新会话 / 空问题都不重复提交', () => {
    expect(shouldAutoSubmit(true, true, '请总结第一章')).toBe(false)
    expect(shouldAutoSubmit(false, false, '请总结第一章')).toBe(false)
    expect(shouldAutoSubmit(false, true, '   ')).toBe(false)
  })
})

/* ---------------- M-017 sessionStorage inflight 恢复 ---------------- */

const NOW = 1_700_000_000_000

function memStore(): InflightStore & { dump: () => Record<string, string> } {
  const m: Record<string, string> = {}
  return {
    getItem: (k) => (k in m ? m[k] : null),
    setItem: (k, v) => {
      m[k] = v
    },
    removeItem: (k) => {
      delete m[k]
    },
    dump: () => ({ ...m }),
  }
}

function rec(over: Partial<InflightRecord> = {}): InflightRecord {
  return {
    q: '请简述文档管理系统的权限设计',
    docIds: [],
    scopeType: 'all',
    startedAt: NOW,
    stage: 'submitting',
    conversationId: null,
    deep: false,
    force: true,
    ...over,
  }
}

describe('inflight 记录读写与过期判定', () => {
  it('write/read 往返一致，clear 后读取为空', () => {
    const store = memStore()
    expect(readInflight(store)).toBeNull()
    writeInflight(store, rec())
    const back = readInflight(store)
    expect(back?.q).toBe('请简述文档管理系统的权限设计')
    expect(back?.stage).toBe('submitting')
    clearInflight(store)
    expect(readInflight(store)).toBeNull()
    expect(Object.keys(store.dump())).toHaveLength(0)
  })

  it('坏 JSON / 缺题面 / 缺时间戳解析为 null', () => {
    expect(parseInflight('{not json')).toBeNull()
    expect(parseInflight('{"q":"","startedAt":1}')).toBeNull()
    expect(parseInflight('{"q":"x","startedAt":"nope"}')).toBeNull()
    expect(parseInflight(null)).toBeNull()
  })

  it('0.5s / 1.5s / 3s 内均有效，超过 5 分钟归档失效', () => {
    for (const elapsed of [500, 1500, 3000]) {
      expect(isInflightValid(rec(), NOW + elapsed)).toBe(true)
    }
    expect(isInflightValid(rec(), NOW + 6 * 60 * 1000)).toBe(false)
    expect(isInflightValid(null, NOW)).toBe(false)
  })
})

describe('decideRecovery（刷新/重挂载不重复 POST）', () => {
  it('已有 conversationId → recover-cid 跳转只读回读', () => {
    const d = decideRecovery(rec({ conversationId: 'conv_abc123' }), NOW)
    expect(d.kind).toBe('recover-cid')
    if (d.kind === 'recover-cid') expect(d.conversationId).toBe('conv_abc123')
  })

  it('尚无 conversationId → recover-list 本地恢复态轮询列表', () => {
    const d = decideRecovery(rec(), NOW + 1500)
    expect(d.kind).toBe('recover-list')
  })

  it('过期 / 损坏记录 → none，可正常走首问；任何 recover 分支都不重新 POST', () => {
    expect(decideRecovery(rec({ startedAt: NOW - 6 * 60 * 1000 }), NOW).kind).toBe('none')
    expect(decideRecovery(null, NOW).kind).toBe('none')
    const d = decideRecovery(rec(), NOW + 3000)
    expect(d.kind).not.toBe('none')
    // 恢复态下首问自动提交必须被拦截（与 shouldAutoSubmit 叠加）
    expect(shouldAutoSubmit(true, true, rec().q)).toBe(false)
  })
})

describe('matchRecoveredConversation（列表匹配新会话）', () => {
  it('题面前缀命中且时间在窗口内 → 匹配', () => {
    const c = {
      title: '请简述文档管理系统的权限设', // 后端题目前 20 字截断
      first_question: '请简述文档管理系统的权限设计',
      created_at: new Date(NOW + 800).toISOString(),
    }
    expect(matchRecoveredConversation(c, rec(), NOW + 1500)).toBe(true)
  })

  it('时间早于 startedAt-5s → 不匹配（避免捞到旧会话）', () => {
    const c = {
      title: '请简述文档管理系统的权限设',
      first_question: '请简述文档管理系统的权限设计',
      created_at: new Date(NOW - 30_000).toISOString(),
    }
    expect(matchRecoveredConversation(c, rec(), NOW + 1500)).toBe(false)
  })

  it('题面不同 → 不匹配', () => {
    const c = { title: '别的问题标题', first_question: '完全不同的另一道题', created_at: new Date(NOW + 500).toISOString() }
    expect(matchRecoveredConversation(c, rec(), NOW + 1500)).toBe(false)
  })

  it('withConversationId 回填 cid 并推进阶段', () => {
    const next = withConversationId(rec(), 'conv_new9')
    expect(next.conversationId).toBe('conv_new9')
    expect(next.stage).toBe('running')
  })
})
