import type { StatsOverview } from '@/api/types'

/** 首页 hero 统计卡条目 */
export interface HomeStatCard {
  id: 'documents' | 'chapters' | 'chunks' | 'unsupported'
  /** 卡片标签（数值下方小字） */
  label: string
  /** 格式化后的数值；null 表示无值，由 StatValue 兜底占位 */
  value: string | null
  loading: boolean
}

/** hero 标题词组：每一行由若干词组组成，词组内部不换行，避免窄屏出现单字孤行 */
export interface HeroPhrase {
  text: string
  accent?: boolean
}

export interface HeroLine {
  phrases: HeroPhrase[]
}

/**
 * 首页 hero 大标题文案分组。
 * 第一行「把整本毕设交给文溯，」、第二行「每一句回答都有据可查。」；
 * 「有据可查」为橙色强调，其余沿用玉青衬线。
 */
export const HOME_HERO_LINES: HeroLine[] = [
  {
    phrases: [{ text: '把整本毕设交给' }, { text: '文溯，' }],
  },
  {
    phrases: [
      { text: '每一句回答都' },
      { text: '有据可查', accent: true },
      { text: '。' },
    ],
  },
]

/**
 * 数字千分位格式化。非法/空值返回 null，交由 StatValue 显示占位，不编造数字。
 * 负数/NaN/Infinity 同样视为非法，回退 null。
 */
export function formatStatNumber(value: number | null | undefined): string | null {
  if (value == null || !Number.isFinite(value)) return null
  return Math.trunc(value).toLocaleString('en-US')
}

/**
 * 组装首页四张统计卡（文档 / 章节 / 向量片段 / 无依据陈述）。
 * 仅做展示层数据组装，不改动查询与业务口径；loading 原样透传给卡片。
 */
export function buildHomeStatCards(
  stats: StatsOverview | undefined,
  loading: boolean,
): HomeStatCard[] {
  return [
    { id: 'documents', label: '篇文档', value: formatStatNumber(stats?.documents), loading },
    { id: 'chapters', label: '个章节', value: formatStatNumber(stats?.chapters), loading },
    { id: 'chunks', label: '向量片段', value: formatStatNumber(stats?.chunks), loading },
    {
      id: 'unsupported',
      label: '无依据陈述',
      value: formatStatNumber(stats?.unsupported_claims),
      loading,
    },
  ]
}
