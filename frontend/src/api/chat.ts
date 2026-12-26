/**
 * 问答域 API 封装（C-01 ~ C-14 / Y-01 / H-02~H-04）
 *
 * - ``startChatStreamV2``：POST /api/chat/stream，携带 conversation_id / history /
 *   doc_ids / deep / force_cite；SSE 分帧解析走 ``api/sse.ts``（本文件不改解析器）。
 * - ``postMessageFeedback``：POST /api/messages/{id}/feedback，写反馈（1/-1/0）。
 *
 * 首页壳层可直接复用 ``startChatStreamV2``；签名见下。
 */
import { API_BASE, request } from './http'
import { postStream, type StreamHandlers } from './sse'

export interface ChatHistoryMessage {
  role: 'user' | 'assistant'
  content: string
}

/** POST /api/chat/stream 请求体（与后端 ``ChatRequest`` 对齐） */
export interface ChatStreamRequest {
  question: string
  conversation_id?: string
  history?: ChatHistoryMessage[]
  /** 限定检索范围的文档 ID 列表（四层检索都生效） */
  doc_ids?: string[]
  /** 深度检索：放宽召回 / 重排条数 */
  deep?: boolean
  /** 强制溯源：false 时不做逐句 / claim 强制校验 */
  force_cite?: boolean
  /** Q-01：/chat/new 首问强制新建会话，不复用最近那条 */
  new_conversation?: boolean
  /** Q-02：重新生成时原地覆盖该 assistant 消息，不追加重复轮次 */
  replace_message_id?: string
}

/**
 * 打开一条问答 SSE 流。
 * @param body  请求体（question / conversation_id / history / doc_ids / deep / force_cite）
 * @param handlers SSE 事件回调（onEvent / onError / signal）
 * @returns ``{ abort }`` 调用 abort 中断读取（C-06 停止）
 */
export function startChatStreamV2(
  body: ChatStreamRequest,
  handlers: StreamHandlers,
): { abort: () => void } {
  return postStream(`${API_BASE}/chat/stream`, body, handlers)
}

export interface FeedbackResponse {
  message_id: string
  feedback: number
  updated_at: string | null
}

/** 消息反馈：1 赞同 / -1 反对 / 0 撤销评价 */
export async function postMessageFeedback(
  messageId: string,
  feedback: 1 | -1 | 0,
): Promise<FeedbackResponse> {
  return request<FeedbackResponse>(`/messages/${messageId}/feedback`, {
    method: 'POST',
    body: { feedback },
  })
}
