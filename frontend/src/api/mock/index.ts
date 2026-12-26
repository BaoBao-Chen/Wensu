/**
 * 本地预览占位桩（mock 模式）。
 *
 * 用途：正式构建强制 VITE_API_MODE=real（见 scripts/assert-real.mjs），mock 模式
 * 仅用于未启动后端时的纯前端本地预览。本桩不提供任何演示文档、假统计数字或
 * 模拟问答流；所有业务数据一律走真实接口，接口未就绪时前端显示空态或「—」。
 */
import type { StreamHandlers } from '../sse'

/** 无事件流占位：不推送任何帧，仅提供可中断句柄 */
export function startMockStream(_handlers: StreamHandlers): { abort: () => void } {
  return { abort: () => {} }
}
