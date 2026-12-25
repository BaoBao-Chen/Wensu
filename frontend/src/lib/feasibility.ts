import { ApiError } from '@/api/http'
import type { FeasibilityComponents, FeasibilityResult } from '@/api/types'

/** 三信号展示名（与后端 components 字段一一对应，契约 §5.3） */
export const FEASIBILITY_SIGNAL_LABELS: Record<keyof Pick<FeasibilityComponents, 'topic_cosine' | 'discipline_match' | 'term_overlap'>, string> = {
  topic_cosine: '主题重合度',
  discipline_match: '学科一致性',
  term_overlap: '术语重合',
}

/** 信号值格式化：保留 4 位小数；信号缺失（null）显示 — */
export function formatSignalValue(value: number | null | undefined): string {
  if (value == null) return '—'
  return value.toFixed(4)
}

/**
 * 是否允许继续发起详情请求：
 * 预检通过、或用户主动强制查看时放行；预检未过（feasible=false）不发详情请求。
 */
export function canProceedDetail(
  feasibility: FeasibilityResult | null,
  force: boolean,
): boolean {
  if (force) return true
  return feasibility != null && feasibility.feasible
}

/** degraded 提示文案；信号齐全时返回 null，不当作错误处理 */
export function degradedNoteText(degraded: boolean): string | null {
  return degraded ? '部分信号缺失，已按可用信号归一化' : null
}

/** 预检错误文案：400 / 404 / 网络异常分别给可读提示，不弹裸 JSON */
export function describeFeasibilityError(err: unknown): { title: string; message: string } {
  if (err instanceof ApiError) {
    if (err.status === 400) {
      return {
        title: '所选两篇文档参数不合法',
        message: err.message || '两篇文档不能相同，且都需要已选中文档。',
      }
    }
    if (err.status === 404) {
      return {
        title: '文档不存在或已被删除',
        message: err.message || '其中一篇文档在库中找不到，请重新选择。',
      }
    }
    if (err.status === 0) {
      return {
        title: '可比性判断请求失败',
        message: '网络请求异常，请检查后端服务后重试。',
      }
    }
    return { title: '可比性判断未通过', message: err.message || '服务暂时不可用，请稍后重试。' }
  }
  return {
    title: '可比性判断未通过',
    message: err instanceof Error ? err.message : '服务暂时不可用，请稍后重试。',
  }
}
