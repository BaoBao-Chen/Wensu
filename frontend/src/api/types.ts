/**
 * 前后端接口契约 v1 — 前端类型定义
 * 字段与《00_前后端接口契约_v1.md》对齐；契约未定义的字段不在这里编造。
 */

/** GET /api/health — 系统状态（模型、维度、切分策略、重排门槛） */
export interface HealthInfo {
  model: string
  dimension: number
  chunk_strategy: string
  rerank_enabled: boolean
  rerank_threshold: number | null
}

/** GET /api/stats/overview — 首页四个统计块 + 最近解析 */
export interface StatsOverview {
  documents: number
  chapters: number
  chunks: number
  unsupported_claims: number
  citation_coverage: number | null
  recent_documents: DocumentSummary[]
}

/** 文档状态机：pending → parsing → cleaning → chunking → embedding → indexed / failed；needs_ocr 为纯图扫描件待 OCR */
export type DocStatus =
  | 'pending'
  | 'parsing'
  | 'cleaning'
  | 'chunking'
  | 'embedding'
  | 'indexed'
  | 'failed'
  | 'needs_ocr'

/** GET /api/documents 列表项（DocumentSummary） */
export interface DocumentSummary {
  doc_id: string
  doc_name: string
  filename: string
  file_type: 'pdf' | 'docx' | string
  size_bytes: number | null
  pages: number | null
  words: number | null
  chapters: number
  chunks: number
  status: DocStatus
  stage: string
  progress: number
  collection: string
  summary_one_line: string | null
  uploaded_at: string
  indexed_at: string | null
  error: string | null
}

/** 分页响应包络（契约 §0） */
export interface PageEnvelope<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

/**
 * GET /api/documents/{doc_id}/chapters 章节树节点。
 * 契约 §2.4：节点带 parent_id 与 children 构成层级；section_id 为节点主键，
 * 后端个别字段可能以 id 返回，client 层做归一化（见 lib/chapters.ts）。
 */
export interface ChapterNode {
  section_id: string
  /** 父节点主键；顶层节点为 null */
  parent_id: string | null
  title: string
  level: number
  page_start: number | null
  page_end: number | null
  char_count: number | null
  chunk_count: number
  has_summary: boolean
  summary: string | null
  children: ChapterNode[]
}

/** 兼容旧引用：章节树节点 */
export type Chapter = ChapterNode

/** POST /api/documents/upload-async / reparse 返回的任务句柄（契约 §2.6） */
export interface JobHandle {
  job_id: string
  doc_id: string | null
  status: string
  filename?: string | null
  error?: string | null
}

/** DELETE /api/documents/{doc_id} 返回体（契约 §2.6） */
export interface DeleteDocumentResult {
  deleted: boolean
  doc_id: string
}

/** SSE jobs/{job_id}/stream 进度帧载荷（stage|progress|done|error） */
export interface JobProgressPayload {
  stage?: string
  progress?: number
  message?: string
  doc_id?: string
  error?: string
}

/** Citation — 问答 / 总结 / 对比共用（契约 §3.3） */
export interface Citation {
  index: number
  source: string
  text_snippet: string
  score: number
  doc_id: string
  doc_name: string
  section_id: string
  section_title: string
  section_path: string
  page_start: number | null
  page_end: number | null
  chunk_id: string
  vector_score: number | null
}

/**
 * SSE event: steps — 检索步骤（契约 §3.2）。
 * 两段式回填：同一 step id 可被后续帧多次更新（第一段为检索阶段实时帧，
 * 第二段为生成结束后的回填帧），前端必须按 id upsert，不得追加重复行。
 */
export interface RetrievalStep {
  id: string
  label: string
  detail: string
  /** 实测耗时 ms；未埋点为 null，前端显示 — */
  elapsed_ms: number | null
  status: 'done' | 'skipped' | 'running'
}

/** SSE event: retrieval — 召回 / 重排指标（已有） */
export interface RetrievalInfo {
  recalled: number
  reranked: number
  threshold: number
}

/** SSE event: verification — 校验结果 + 拒答原因 */
export interface Verification {
  passed: boolean
  /** 后端契约字段：在引用片段中找不到出处的论断（数字等）清单 */
  unsupported_claims?: string[]
  refused_by: string | null
}

/** GET /api/conversations 列表项（后端列表项含 id/title/pinned/updated_at；message_count/doc_names/badges 为契约扩展字段，未返回时为 null/空） */
export interface ConversationSummary {
  conversation_id: string
  title: string
  first_question: string
  message_count: number | null
  pinned: boolean
  updated_at: string
  doc_names: string[]
  badges: string[]
}

/** POST /api/compare 响应（契约 §5.1；alignment_score/difference_cards 为扩展字段，后端未返回时缺省） */
export interface ComparisonResult {
  comparison_id?: string
  alignment_score?: number
  dimensions?: string[]
  matrix: ComparisonMatrixRow[]
  conclusion: string
  differences: string[]
  difference_cards?: DifferenceCard[]
}

/** GET /api/compare?limit=20 历史对比摘要 */
export interface CompareSummary {
  id: string
  doc_ids: string[]
  dimensions: string[]
  question: string | null
  created_at: string
  alignment_score?: number | null
  doc_names?: string[]
}

export interface ComparisonMatrixRow {
  dimension: string
  cells: ComparisonCell[]
}

export interface ComparisonCell {
  doc_id: string
  dimension: string
  found: boolean
  text: string
  citations: Citation[]
  note: string | null
  conflict: boolean
}

export interface DifferenceCard {
  category: 'method' | 'metric' | 'reusable'
  title: string
  detail: string
  doc_ids: string[]
  citations: { doc_id: string; section_title: string; page_start: number }[]
}

/** 导出弹窗请求体（契约 §6.5） */
export interface ExportRequest {
  scope: 'current' | 'selected' | 'all'
  conversation_ids: string[]
  format: 'json' | 'md' | 'pdf'
  include: { citations: boolean; retrieval: boolean; verification: boolean; metadata: boolean }
  filter: { from: string | null; to: string | null; query: string | null }
}

/** POST /api/compare/detail — 单条证据片段（对比详情视图） */
export interface CompareEvidence {
  chunk_id: string
  doc_id: string
  doc_name: string
  source: string
  section_title: string
  section_path: string
  page_start: number | null
  page_end: number | null
  score: number
  vector_score: number | null
  text: string
  text_snippet: string
}

/** POST /api/compare/detail — 单篇文档的对比详情块 */
export interface CompareDocDetail {
  doc_id: string
  doc_name: string
  found: boolean
  evidence_count: number
  summary: string
  evidences: CompareEvidence[]
}

/** POST /api/compare/detail 响应：逐文档证据 + 摘要 + 差异点 */
export interface CompareDetailResult {
  question: string
  collection: string
  docs: CompareDocDetail[]
  conclusion: string
  differences: string[]
}

/** POST /api/compare/feasibility — 可比性三信号分量（契约 §5.3） */
export interface FeasibilityComponents {
  /** 主题质心余弦（[0,1]）；信号不可用时为 null */
  topic_cosine: number | null
  /** 学科匹配分（[0,1]）；学科打标失败为 null */
  discipline_match: number | null
  /** 术语 2-gram Jaccard 重合度（[0,1]） */
  term_overlap: number | null
  /** 两侧学科标签（后端扩展字段，缺失时为 undefined） */
  discipline?: {
    left: { l1: string; l2: string; keywords: string[] } | null
    right: { l1: string; l2: string; keywords: string[] } | null
  }
  /** 实际生效权重（信号缺失时重归一化，后端扩展字段） */
  effective_weights?: Record<string, number>
}

/** POST /api/compare/feasibility 响应：三层信号合成打分 + 阈值判定 */
export interface FeasibilityResult {
  /** 是否通过预检；false 时前端不发起 /detail */
  feasible: boolean
  /** 合成分（[0,1]，缺信号时按可用信号重归一化） */
  score: number
  /** 标定阈值（当前 0.55） */
  threshold: number
  /** 后端给的中文结论原文 */
  reason: string
  components: FeasibilityComponents
  signals_version?: string
  /** 部分信号缺失（如学科打标失败）时为 true，按可用信号归一化，不当作错误 */
  degraded: boolean
}

/** POST /api/compare/feasibility 请求体 */
export interface FeasibilityRequest {
  left_doc_id: string
  right_doc_id: string
}

/** POST /api/export — 导出引用项 */
export interface ExportCitationPayload {
  doc_id?: string
  doc_name?: string
  section_title?: string
  section_path?: string
  page_start?: number | null
  page_end?: number | null
  text_snippet?: string
  score?: number | null
}

/** POST /api/export — 导出请求体（问答 / 对比统一打包） */
export interface ExportPayload {
  kind: 'qa' | 'compare'
  format: 'md' | 'json' | 'pdf'
  title?: string | null
  question: string
  answer: string
  citations: ExportCitationPayload[]
  comparison?: { conclusion: string; differences: string[]; docs?: unknown[] } | null
}
