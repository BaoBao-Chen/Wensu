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
  /** 单文件上传体积上限（MB），前端文案与校验以此为准 */
  max_upload_size_mb?: number
}

/** GET /api/stats/overview — 首页四个统计块 + 最近解析 */
export interface StatsOverview {
  documents: number
  chapters: number
  chunks: number
  unsupported_claims: number
  citation_coverage: number | null
  /** Q-13：后端统一口径的百分比（一位小数），各处展示只用这个字段 */
  citation_coverage_percent?: number | null
  /** Q-13：覆盖率分子分母（有引用的轮次 / 有答案的轮次），用于说明口径 */
  citation_stats?: { answered: number; with_citation: number }
  recent_documents: DocumentSummary[]
}

/** 文档状态机：pending → parsing → cleaning → chunking → embedding → indexed / failed；
 *  扫描件分支：needs_ocr → ocr_running → indexed；ocr_failed 可再次触发。 */
export type DocStatus =
  | 'pending'
  | 'parsing'
  | 'cleaning'
  | 'chunking'
  | 'embedding'
  | 'indexed'
  | 'failed'
  | 'needs_ocr'
  | 'ocr_running'
  | 'ocr_failed'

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
  /** 文档分类（主文档 / 对比对象 / 参考文献）；未设置为 null */
  category?: DocCategory | null
}

/** 文档分类（L-17）：后端 documents.category 列 */
export type DocCategory = 'primary' | 'compare' | 'reference'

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

/** SSE event: retrieval — 召回 / 重排指标（字段与后端 rag_engine 的 metric 字典一致） */
export interface RetrievalInfo {
  /** 向量召回候选数 */
  candidates: number
  /** 重排后保留的证据条数 */
  kept: number
  /** 证据门槛（evidence_min_score） */
  gate_threshold: number | null
  /** 命中证据的最高分 */
  evidence_max_score: number | null
  /** 是否通过证据门槛 */
  evidence_passed: boolean
  /** 无证据拒答 */
  no_evidence?: boolean
  rerank_model?: string
  rerank_degraded?: boolean
  rerank_reason?: string
  rerank_latency_ms?: number | null
  recall_latency_ms?: number | null
  /** 得分四桶分布（后端按候选分数分箱统计，缺省时前端不渲染该块） */
  score_buckets?: { label: string; count: number }[]
  /** 跨文档通道命中信息（对比/多文档场景才出现） */
  cross_doc?: boolean
  cross_doc_groups?: Record<string, number>
}

/** SSE event: verification — 校验结果 + 拒答原因 + 支撑率 */
export interface Verification {
  passed: boolean
  /** 在引用片段中找不到出处的论断（数字等）清单 */
  unsupported_claims?: string[]
  refused_by: string | null
  /** 逐句支撑率（[0,1]）；后端未计算时为 undefined */
  support_score?: number | null
  supported_claim_ratio?: number | null
  unsupported_sentences?: string[]
}

/** GET /api/conversations 列表项（后端列表项含 id/title/pinned/updated_at；message_count/doc_names/badges 为契约扩展字段，未返回时为 null/空） */
export interface ConversationSummary {
  conversation_id: string
  title: string
  first_question: string
  message_count: number | null
  /** 该会话累计引用片段数（后端聚合 messages.citations_json） */
  citation_count?: number | null
  pinned: boolean
  updated_at: string
  doc_names: string[]
  badges: string[]
}

/** 会话详情里的一条消息（GET /api/conversations/{id}） */
export interface ConversationMessage {
  id: string
  conversation_id?: string
  turn_index: number
  role: 'user' | 'assistant'
  content: string
  citations: Citation[]
  retrieval?: RetrievalInfo | null
  verification?: Verification | null
  model?: string | null
  no_context?: boolean
  latency_ms?: number | null
  feedback?: number
  created_at: string
}

/** 会话详情（GET /api/conversations/{id}） */
export interface ConversationDetail {
  conversation_id: string
  title: string
  pinned: boolean
  updated_at: string
  collection?: string
  messages: ConversationMessage[]
}

/** 问答的一轮（turns 模型：C-01/C-02 与 Y-01 共用） */
export interface ChatTurn {
  index: number
  question: string
  answer: string
  steps: RetrievalStep[]
  citations: Citation[]
  retrieval: RetrievalInfo | null
  verification: Verification | null
  /** 后端落库的 assistant message id（C-05 反馈要用） */
  messageId: string | null
  status: 'streaming' | 'done' | 'error' | 'refused' | 'stopped'
  error?: string | null
  /** 本轮反馈：1 赞同 / -1 反对 / 0 未评价 */
  feedback?: number
  /** 是否来自历史回填（历史态不渲染 7 步卡，因为 steps 未落库） */
  fromHistory?: boolean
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

/** POST /api/compare/detail 响应：逐文档证据 + 摘要 + 差异点 + 矩阵 + 对齐度 */
export interface CompareDetailResult {
  question: string
  collection: string
  docs: CompareDocDetail[]
  conclusion: string
  differences: string[]
  /** 维度对齐表（P-03）：阶段 2 产出的 AlignedRow 透出，6 行 × N 列 */
  matrix?: ComparisonMatrixRow[]
  /** 方法差异 / 指标口径 / 可复用 三类卡片（P-04） */
  difference_cards?: DifferenceCard[]
  /** 维度对齐度（P-05，后端计算） */
  alignment?: AlignmentScore | null
  /** 本次对比实际使用的维度 */
  dimensions?: string[]
  /** 落库后的对比 id（P-08） */
  comparison_id?: string | null
  /** Q-14：本次返回的是「同输入复用」的历史结果（差异数/对齐度与上次完全一致） */
  reused?: boolean
  created_at?: string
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

/** POST /api/compare/feasibility/candidates — 单个候选文档的可比性结论 */
export interface FeasibilityCandidateItem {
  /** 候选文档 id（不含首篇自身） */
  doc_id: string
  /** 是否与首篇可比；false 时前端置灰、不可选中 */
  feasible: boolean
  /** 合成分（[0,1]） */
  score: number
  /** 后端产出的中文结论理由，hover 展示 */
  reason: string
  /** 命中持久化缓存（分量复用，仅按当前阈值重算派生值）；旧后端可能不下发 */
  cached?: boolean
  /** 本次命中/未命中耗时（秒）；旧后端可能不下发 */
  cache_age_s?: number
}

/** POST /api/compare/feasibility/candidates 响应：首篇与其余全部候选的批量结论 */
export interface FeasibilityCandidatesResult {
  left_doc_id: string
  threshold: number
  /** 本次请求全部候选是否都来自持久化缓存；旧后端可能不下发 */
  cached?: boolean
  /** 最旧一条候选的耗时（秒）；旧后端可能不下发 */
  cache_age_s?: number
  items: FeasibilityCandidateItem[]
}

/** GET /api/compare/feasibility/matrix 单对分量 + 派生结论 */
export interface FeasibilityMatrixItem {
  doc_a: string
  doc_b: string
  /** 主题质心余弦（[0,1]） */
  cos_theme: number
  /** 学科匹配分（[0,1]）；信号不可用时为 null */
  discipline_agree: number | null
  /** 术语 2-gram Jaccard 重合度（[0,1]） */
  term_jaccard: number
  /** 合成分（[0,1]） */
  score: number
  /** 是否可比 */
  feasible: boolean
  /** 中文结论理由 */
  reason: string
  /** 至少一端标签缺失时为 true（rule 派生不算 degraded） */
  degraded: boolean
}

/** 矩阵覆盖统计 */
export interface FeasibilityCoverage {
  total: number
  computed: number
  complete: number
  degraded: number
  /** 至少一端为 rule 派生的对数（llm/rule 混用异质性可见） */
  rule_pairs: number
  /** 文档标签来源分布：llm / rule / null → 数量 */
  source_profiles?: Record<string, number>
  pending_tag: number
  pending_tag_ids: string[]
  complete_ratio: number
}

/** GET /api/compare/feasibility/matrix 整矩阵快照（进页面拉一次，切换本地派生） */
export interface FeasibilityMatrixResult {
  matrix_version: string
  threshold: number
  /** 后台预热 / 补算进行中；前端不把半成品当最终矩阵 */
  refreshing: boolean
  coverage: FeasibilityCoverage
  items: FeasibilityMatrixItem[]
}

/** GET /api/documents/ocr-status — 单文档 OCR 状态（注册表状态 + 离线缓存命中标记） */
export interface OcrDocStatus {
  status: DocStatus
  /** 是否已存在离线 OCR 解析缓存（page_*.md 在位，可直接复用） */
  has_cache: boolean
  /** 最近一次 OCR 任务句柄 */
  ocr_job_id: string | null
  error: string | null
}

/** GET /api/ocr/status — 云端 OCR 可达性探测结果 */
export interface OcrCloudStatus {
  configured: boolean
  available: boolean
  retryable: boolean
  reason: string
  provider: string
}

/** GET /api/documents/ocr-status — doc_id → OCR 状态映射 */
export interface OcrStatusMap {
  items: Record<string, OcrDocStatus>
  total: number
}

/** POST /api/documents/{doc_id}/ocr 返回句柄 */
export interface OcrTriggerResult {
  job_id: string
  doc_id: string
  status: string
  /** 命中已有进行中任务时为 true（幂等，未并排起第二个） */
  reused: boolean
  has_cache: boolean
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

/** POST /api/export — 导出请求体（问答 / 对比 / 章节 / 文档 统一打包） */
export interface ExportPayload {
  kind: 'qa' | 'compare' | 'chapter' | 'document'
  format: 'md' | 'json' | 'pdf'
  title?: string | null
  question: string
  answer: string
  citations: ExportCitationPayload[]
  comparison?: { conclusion: string; differences: string[]; docs?: unknown[] } | null
  /** kind=chapter / document 时定位目标 */
  doc_id?: string | null
  section_id?: string | null
  /** 章节/文档导出的范围：chapter = 单章，document = 全文摘要 + 章节清单 */
  scope?: 'chapter' | 'document' | null
}

/** 维度对齐度（P-05，全部由后端计算；分项缺失时为 null，前端显示「—」） */
export interface AlignmentScore {
  /** 加权总体分（[0,1]）；全部信号缺失时为 null */
  overall: number | null
  components: {
    /** 方法重合 */
    method: number | null
    /** 术语一致 */
    terminology: number | null
    /** 指标可比 */
    metric: number | null
    /** 结论互证 */
    conclusion: number | null
  }
  /** 实际参与加权的分项权重（缺失分项已重归一化） */
  weights?: Record<string, number>
}

/** 会话打包导出请求体（E-06，POST /api/export/conversations） */
export interface ConversationExportRequest {
  scope: 'current' | 'selected' | 'all'
  conversation_ids: string[]
  format: 'json' | 'markdown' | 'pdf'
  include: {
    citations: boolean
    retrieval: boolean
    verification: boolean
    metadata: boolean
  }
  filter?: { from: string | null; to: string | null; query: string | null }
}

/** 消息反馈（C-05，POST /api/messages/{id}/feedback） */
export interface MessageFeedbackResult {
  message_id: string
  feedback: number
  updated_at?: string | null
}

/** 历史批量操作（Y-06，POST /api/conversations/batch） */
export interface BatchConversationsResult {
  action: 'delete' | 'pin' | 'unpin'
  affected: number
  ids: string[]
}

/** 文档重建索引（L-08 补后端，POST /api/documents/rebuild-index） */
export interface RebuildIndexResult {
  job_id: string
  status: string
  documents: number
}

/** 文档重命名 / 分类（L-18、L-17，PATCH /api/documents/{id}） */
export interface DocumentPatchRequest {
  title?: string
  category?: DocCategory | null
}

/** 视图偏好（网格 / 列表切换，服务端持久化） */
export interface ViewPreference {
  view: 'grid' | 'list'
}

/** 命令面板搜索结果（⌘K，GET /api/search/quick） */
export interface QuickSearchItem {
  type: 'document' | 'conversation' | 'page'
  id: string
  title: string
  subtitle: string
  /** 文档搜索结果可直接定位到的章节 */
  section_id?: string | null
}

export interface QuickSearchResult {
  items: QuickSearchItem[]
  total: number
}
