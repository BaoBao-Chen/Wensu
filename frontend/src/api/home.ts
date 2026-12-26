/**
 * 首页 / 顶栏 / 侧栏壳层（SHELL 域）专用接口封装。
 * 统计与文档列表复用 queries.ts 的共享 hook；本文件只放壳层独有的归一化逻辑。
 */

/** GET /api/health 真实字段归一化结果（别名兼容读取，不写死任何值） */
export interface SystemHealth {
  /** 大模型名 */
  llmModel: string | null
  /** 向量模型名 */
  embeddingModel: string | null
  /** 向量维度 */
  embeddingDimension: number | null
  /** 切块策略 */
  chunkStrategy: string | null
  /** 重排开关；接口未返回时为 null */
  rerankEnabled: boolean | null
  /** 重排模型 */
  rerankModel: string | null
  /** 证据最低分阈值 */
  evidenceMinScore: number | null
}

function readString(v: unknown): string | null {
  if (v === null || v === undefined || v === '') return null
  return String(v)
}

function readNumber(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

/**
 * 把 /api/health 原始 JSON 归一化为壳层展示字段。
 * 后端现网字段为 llm_model / embedding_dimension / rerank_model 等；
 * HealthInfo 上的 model / dimension 别名同样兼容读取。
 */
export function normalizeHealth(raw: unknown): SystemHealth {
  const r = (raw ?? {}) as Record<string, unknown>
  return {
    llmModel: readString(r.llm_model ?? r.model),
    embeddingModel: readString(r.embedding_model),
    embeddingDimension: readNumber(r.embedding_dimension ?? r.dimension),
    chunkStrategy: readString(r.chunk_strategy),
    rerankEnabled: typeof r.rerank_enabled === 'boolean' ? r.rerank_enabled : null,
    rerankModel: readString(r.rerank_model),
    evidenceMinScore: readNumber(r.evidence_min_score),
  }
}
