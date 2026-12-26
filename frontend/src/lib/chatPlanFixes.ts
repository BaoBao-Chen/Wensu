/**
 * 问答页缺陷修复配套的纯函数集合（M-016 / M-017 / M-039 / M-050 / M-054 / M-055）。
 *
 * 这些函数不依赖 React 组件与全局 store，便于单测覆盖：
 * - 链接协议白名单（M-039）：危险协议不渲染可点击 href；
 * - 历史消息配对（M-054）：孤立 user 消息不再被静默丢弃；
 * - 拒答原因中文化（M-055）；
 * - 文档范围快照口径（M-050）；
 * - SSE 错误帧兜底解析（M-016）。
 */
import type {
  ChatTurn,
  Citation,
  ConversationMessage,
  RetrievalInfo,
  RetrievalStep,
  Verification,
} from '@/api/types'

/* ------------------------------------------------------------------ */
/* M-039：Markdown 链接协议白名单                                       */
/* ------------------------------------------------------------------ */

/** 允许的外链协议（小写、带冒号） */
const SAFE_PROTOCOLS = ['http:', 'https:', 'mailto:']

/**
 * 判定 href 是否为安全可点击链接；不安全时返回 null。
 *
 * 白名单：
 * - ``http:`` / ``https:`` / ``mailto:``；
 * - 站内相对路径（``/``、``./``、``../``、裸路径）；
 * - ``#`` 锚点、``?`` 相对查询；协议相对 ``//`` 补成 https。
 *
 * 黑名单：``javascript:`` / ``data:`` / ``vbscript:`` 等，含前导空白、
 * 控制字符、大小写混淆（如 ``JaVaScRiPt:``）一律判为不安全。
 * 注意：react-markdown 传入的 href 已是解码后字符串，这里再做一次归一化。
 */
export function safeHref(href: string | null | undefined): string | null {
  if (href == null) return null
  const trimmed = String(href).replace(/^[\s\x00-\x1f\x7f]+/, '')
  if (!trimmed) return null

  // 协议相对 URL：//host/path
  if (trimmed.startsWith('//')) return `https:${trimmed}`

  // 锚点 / 站内相对路径 / 相对查询
  if (trimmed.startsWith('#') || trimmed.startsWith('/') || trimmed.startsWith('?')) {
    return trimmed
  }
  if (trimmed.startsWith('./') || trimmed.startsWith('../')) return trimmed

  // 带协议的形式：抽出协议做白名单比对
  const protoMatch = /^([a-z][a-z0-9+.-]*:)/i.exec(trimmed)
  if (protoMatch) {
    const proto = protoMatch[1].toLowerCase()
    if (SAFE_PROTOCOLS.includes(proto)) return trimmed
    return null
  }

  // 无协议裸路径，按站内相对路径处理
  return trimmed
}

/* ------------------------------------------------------------------ */
/* M-055：refused_by 中文映射                                           */
/* ------------------------------------------------------------------ */

/** 后端 ``refused_by`` 取值（见 backend/app/core/refusal.py：gate/answer/support/entity_attr/none） */
const REFUSED_BY_LABELS: Record<string, string> = {
  gate: '未检索到足够相关的原文依据',
  retrieval: '未检索到足够相关的原文片段',
  rerank: '候选片段相关度未达到采信门槛',
  answer: '生成答案未能通过原文依据校验',
  support: '证据支撑不足',
  support_gate: '证据支撑不足',
  entity_attr: '问题涉及的实体与属性在原文中缺少对应依据',
}

/**
 * 把后端内部枚举 ``refused_by`` 翻译成用户可读的中文说明。
 * 未知枚举值兜底为统一提示，不再把英文原值拼到界面上；``none`` 返回空串。
 */
export function refusedByLabel(value: string | null | undefined): string {
  if (!value) return '证据或答案校验未通过'
  const v = value.trim().toLowerCase()
  if (!v || v === 'none') return ''
  return REFUSED_BY_LABELS[v] ?? '证据或答案校验未通过'
}

/* ------------------------------------------------------------------ */
/* M-050：本轮文档范围快照口径                                          */
/* ------------------------------------------------------------------ */

/**
 * 气泡副文案口径：
 * - 有本轮快照（新发起的轮次）：按快照显示「已选 N 篇文档」/「全库检索」；
 * - 历史回读无快照：不伪造「已选 N 篇」，按引用去重 doc_id 计数显示
 *   「引用 X 篇文档」；无引用时显示「全库检索」。
 */
export function describeTurnScope(
  turn: Pick<ChatTurn, 'citations'>,
  snapshot?: string[] | null,
): string {
  if (snapshot) {
    return snapshot.length > 0 ? `已选 ${snapshot.length} 篇文档` : '全库检索'
  }
  const docCount = new Set(
    turn.citations.map((c: Citation) => c.doc_id).filter(Boolean),
  ).size
  return docCount > 0 ? `引用 ${docCount} 篇文档` : '全库检索'
}

/* ------------------------------------------------------------------ */
/* M-054：历史消息配对（孤立 user 消息也保留）                          */
/* ------------------------------------------------------------------ */

/** 历史消息的 retrieval 元信息可能是 ``{retrieval, verification}`` 包装，拆开回退到字段 */
export function unwrapRetrieval(msg: ConversationMessage): {
  retrieval: RetrievalInfo | null
  verification: Verification | null
} {
  const raw = msg.retrieval as unknown as Record<string, unknown> | null
  if (raw && typeof raw === 'object' && ('retrieval' in raw || 'verification' in raw)) {
    return {
      retrieval: (raw.retrieval as RetrievalInfo | null) ?? null,
      verification: (raw.verification as Verification | null) ?? msg.verification ?? null,
    }
  }
  return { retrieval: msg.retrieval ?? null, verification: msg.verification ?? null }
}

/**
 * 把后端消息列表配对成 turns。
 *
 * 与旧实现的差别：未配对的 user 消息不再被静默丢弃——
 * - 按 turn_index / id 排序，维护一条「待配对 user」；
 * - 遇到 assistant 与最近待配对 user 合成一轮；没有 user 的 assistant 兜底 question 为空；
 * - 遍历结束后仍未配对的 user 各生成一条 ``status: 'error'``、``answer: ''`` 的轮次，
 *   展示用户原问题并标注「回答未完成或已中断」。
 */
export function buildHistoryTurns(messages: ConversationMessage[]): ChatTurn[] {
  const sorted = [...messages].sort(
    (a, b) => a.turn_index - b.turn_index || a.id.localeCompare(b.id),
  )
  const turns: ChatTurn[] = []
  let pendingUser: ConversationMessage | null = null
  let index = 0

  const flushOrphanUser = () => {
    if (!pendingUser) return
    turns.push({
      index: index++,
      question: pendingUser.content,
      answer: '',
      steps: [] as RetrievalStep[],
      citations: [],
      retrieval: null,
      verification: null,
      messageId: null,
      status: 'error',
      error: '该次回答未完成或已中断',
      feedback: 0,
      fromHistory: true,
    })
    pendingUser = null
  }

  for (const m of sorted) {
    if (m.role === 'user') {
      flushOrphanUser()
      pendingUser = m
      continue
    }
    const { retrieval, verification } = unwrapRetrieval(m)
    turns.push({
      index: index++,
      question: pendingUser?.content ?? '',
      answer: m.content,
      steps: [] as RetrievalStep[],
      citations: m.citations ?? [],
      retrieval,
      verification,
      messageId: m.id,
      status: 'done',
      feedback: m.feedback ?? 0,
      fromHistory: true,
    })
    pendingUser = null
  }
  flushOrphanUser()
  return turns
}

/* ------------------------------------------------------------------ */
/* M-017：首问自动提交判定                                              */
/* ------------------------------------------------------------------ */

/**
 * 是否在挂载时自动提交首问：
 * - 同次挂载已触发过（``started``=true）不再重复；
 * - 仅新会话（``isNew``）且地址栏带非空问题。
 * 整页刷新后内存 ``started`` 会清零，彻底防重放需要后端 nonce/幂等会话预创建配合。
 */
export function shouldAutoSubmit(started: boolean, isNew: boolean, q: string): boolean {
  return !started && isNew && q.trim().length > 0
}

/* ------------------------------------------------------------------ */
/* M-016：SSE 错误帧兜底解析                                            */
/* ------------------------------------------------------------------ */

/**
 * 从错误帧载荷里提取可读文案。兼容：
 * - 纯字符串（后端当前 ``data: str(exc)``）；
 * - ``{message}`` / ``{detail}`` / ``{error}`` / ``{reason}`` 对象。
 * 解析不出时返回通用中文兜底，绝不向调用方抛 TypeError。
 */
export function extractStreamError(data: unknown): string {
  if (data == null) return '回答中断，请稍后重试'
  if (typeof data === 'string') return data.trim() || '回答中断，请稍后重试'
  if (typeof data === 'object') {
    const d = data as Record<string, unknown>
    for (const key of ['message', 'detail', 'error', 'reason']) {
      const v = d[key]
      if (typeof v === 'string' && v.trim()) return v.trim()
      if (v instanceof Error && v.message) return v.message
    }
  }
  return '回答中断，请稍后重试'
}

/* ------------------------------------------------------------------ */
/* M-017：sessionStorage 进行中会话恢复（刷新 / 重挂载防重复提交）        */
/* ------------------------------------------------------------------ */

export const INFLIGHT_STORAGE_KEY = 'wensu_chat_inflight'
/** 进行中记录有效期：超过 5 分钟视为过期归档，不再恢复 */
export const INFLIGHT_TTL_MS = 5 * 60 * 1000
/** 列表匹配时间窗口：会话创建时间晚于 startedAt - 5s 才算本次新建 */
const MATCH_WINDOW_MS = 5_000

export type InflightStage = 'submitting' | 'running'

/** 首问进行中记录（只在新会话首轮写入；追问 /chat/{id} 不写） */
export interface InflightRecord {
  q: string
  docIds: string[]
  scopeType: 'all' | 'selected'
  startedAt: number
  stage: InflightStage
  conversationId: string | null
  deep: boolean
  force: boolean
}

/** 可注入的存储抽象，便于在无 DOM 环境下单测 */
export interface InflightStore {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

export function parseInflight(raw: string | null): InflightRecord | null {
  if (!raw) return null
  let obj: unknown
  try {
    obj = JSON.parse(raw)
  } catch {
    return null
  }
  if (!obj || typeof obj !== 'object') return null
  const o = obj as Partial<InflightRecord>
  if (typeof o.q !== 'string' || !o.q.trim()) return null
  if (typeof o.startedAt !== 'number' || !Number.isFinite(o.startedAt)) return null
  return {
    q: o.q.trim(),
    docIds: Array.isArray(o.docIds)
      ? o.docIds.filter((x): x is string => typeof x === 'string')
      : [],
    scopeType: o.scopeType === 'selected' ? 'selected' : 'all',
    startedAt: o.startedAt,
    stage: o.stage === 'running' ? 'running' : 'submitting',
    conversationId: typeof o.conversationId === 'string' && o.conversationId ? o.conversationId : null,
    deep: o.deep === true,
    force: o.force !== false,
  }
}

export function serializeInflight(rec: InflightRecord): string {
  return JSON.stringify(rec)
}

export function readInflight(store: InflightStore): InflightRecord | null {
  return parseInflight(store.getItem(INFLIGHT_STORAGE_KEY))
}

export function writeInflight(store: InflightStore, rec: InflightRecord): void {
  store.setItem(INFLIGHT_STORAGE_KEY, serializeInflight(rec))
}

/** 仅在明确终态（done / error / 主动停止 / 外部中止）调用；进行中不得清除 */
export function clearInflight(store: InflightStore): void {
  store.removeItem(INFLIGHT_STORAGE_KEY)
}

/** 记录是否仍有效：未过期、阶段为 submitting/running */
export function isInflightValid(
  rec: InflightRecord | null,
  now: number,
  ttlMs: number = INFLIGHT_TTL_MS,
): boolean {
  if (!rec) return false
  if (rec.stage !== 'submitting' && rec.stage !== 'running') return false
  return now - rec.startedAt <= ttlMs
}

export type RecoveryDecision =
  | { kind: 'none' }
  | { kind: 'recover-cid'; conversationId: string; record: InflightRecord }
  | { kind: 'recover-list'; record: InflightRecord }

/**
 * 挂载时的恢复判定：
 * - 无有效记录 → none（可正常走首问）；
 * - 已有 conversationId → recover-cid，直接跳转该会话只读回读；
 * - 尚无 conversationId → recover-list，本地展示问题 + 轮询列表找新会话。
 * 任何 recover 分支都绝不重新 POST 发起新流。
 */
export function decideRecovery(rec: InflightRecord | null, now: number): RecoveryDecision {
  if (!rec || !isInflightValid(rec, now)) return { kind: 'none' }
  if (rec.conversationId) {
    return { kind: 'recover-cid', conversationId: rec.conversationId, record: rec }
  }
  return { kind: 'recover-list', record: rec }
}

/** 会话列表项结构（与 ConversationSummary 对齐，created_at 可选） */
export interface RecoverableConversation {
  title?: string | null
  first_question?: string | null
  created_at?: string | null
  updated_at?: string | null
}

/**
 * 列表中是否匹配本次刚创建的会话：
 * - 题面命中：first_question 完全相等，或后端标题为题目前 20 字时按前缀命中；
 * - 时间窗口：created_at/updated_at 晚于 startedAt - 5s（缺失时间戳不否决）。
 */
export function matchRecoveredConversation(
  c: RecoverableConversation,
  rec: InflightRecord,
  now: number,
): boolean {
  const q = rec.q.trim()
  const question = (c.first_question ?? '').trim()
  const title = (c.title ?? '').trim()
  const questionHit = !!question && (question === q || q.startsWith(question))
  const titleHit = !!title && q.startsWith(title)
  if (!questionHit && !titleHit) return false
  const tsRaw = c.created_at ?? c.updated_at
  if (tsRaw) {
    const ts = Date.parse(tsRaw)
    if (Number.isFinite(ts) && ts < rec.startedAt - MATCH_WINDOW_MS) return false
  }
  void now
  return true
}

/** 收到 conversation 帧后回填会话 id，阶段推进为 running */
export function withConversationId(rec: InflightRecord, cid: string): InflightRecord {
  return { ...rec, conversationId: cid, stage: 'running' }
}
