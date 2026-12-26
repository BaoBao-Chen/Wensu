import { describe, expect, it } from 'vitest'
import { groupConversations } from './conversations'
import type { ConversationSummary } from '@/api/types'

const now = new Date('2026-12-26T10:00:00+08:00')

const mk = (
  id: string,
  pinned: boolean,
  updatedAt: string,
): ConversationSummary => ({
  conversation_id: id,
  title: id,
  first_question: id,
  message_count: null,
  pinned,
  updated_at: updatedAt,
  doc_names: [],
  badges: [],
})

describe('groupConversations（置顶 / 今天 / 7 天内 / 更早）', () => {
  it('按时间与置顶标记分组，顺序固定', () => {
    const items = [
      mk('p1', true, '2026-12-26T09:00:00+08:00'),
      mk('t1', false, '2026-12-26T08:00:00+08:00'),
      mk('w1', false, '2026-12-23T08:00:00+08:00'),
      mk('e1', false, '2026-12-01T08:00:00+08:00'),
      mk('bad', false, ''),
    ]
    const groups = groupConversations(items, now)
    expect(groups.map((g) => g.key)).toEqual(['pinned', 'today', 'week', 'earlier'])
    expect(groups[0].items.map((c) => c.conversation_id)).toEqual(['p1'])
    expect(groups[1].items.map((c) => c.conversation_id)).toEqual(['t1'])
    expect(groups[2].items.map((c) => c.conversation_id)).toEqual(['w1'])
    expect(groups[3].items.map((c) => c.conversation_id)).toEqual(['e1', 'bad'])
  })

  it('空输入返回四个空组', () => {
    const groups = groupConversations([], now)
    expect(groups.every((g) => g.items.length === 0)).toBe(true)
  })
})
