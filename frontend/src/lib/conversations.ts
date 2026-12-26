import type { ConversationSummary } from '@/api/types'

export type ConversationGroupKey = 'pinned' | 'today' | 'week' | 'earlier'

export interface ConversationGroup {
  key: ConversationGroupKey
  label: string
  items: ConversationSummary[]
}

const DAY_MS = 24 * 60 * 60 * 1000

function sameDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  )
}

/**
 * 按时间把会话分成「置顶 / 今天 / 7 天内 / 更早」四组。
 * 置顶会话单独成组；时间无法解析的会话归入「更早」，不编造相对时间。
 * 分组内顺序保持后端返回顺序。
 */
export function groupConversations(
  items: ConversationSummary[],
  now: Date = new Date(),
): ConversationGroup[] {
  const pinned: ConversationSummary[] = []
  const today: ConversationSummary[] = []
  const week: ConversationSummary[] = []
  const earlier: ConversationSummary[] = []

  for (const conv of items) {
    const time = new Date(conv.updated_at)
    if (Number.isNaN(time.getTime())) {
      earlier.push(conv)
      continue
    }
    if (conv.pinned) {
      pinned.push(conv)
    } else if (sameDay(time, now)) {
      today.push(conv)
    } else if (now.getTime() - time.getTime() <= 7 * DAY_MS) {
      week.push(conv)
    } else {
      earlier.push(conv)
    }
  }

  return [
    { key: 'pinned', label: '置顶', items: pinned },
    { key: 'today', label: '今天', items: today },
    { key: 'week', label: '7 天内', items: week },
    { key: 'earlier', label: '更早', items: earlier },
  ]
}
