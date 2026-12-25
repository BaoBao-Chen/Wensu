# SmartKB 架构设计

## 1. 系统总览

```
┌──────────────────────────────────────────────────────────────────┐
│                          用户 / 浏览器                             │
└──────────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
┌──────────────────────────────────────────────────────────────────┐
│             Streamlit 前端 (frontend/)  :8501                     │
│   知识库管理 · 智能问答 · 系统配置 · 章节总结 · 跨文档对比 · 历史与导出 │
└──────────────────────────────────────────────────────────────────┘
                                 │ HTTP / SSE
                                 ▼
┌──────────────────────────────────────────────────────────────────┐
│             FastAPI 后端 (app/)  :8000                            │
│   ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌────────────┐ │
│   │ /api/chat  │ │ /api/compare│ │ /api/...   │ │ /api/health│ │
│   │ 问答路由    │ │ 对比路由    │ │ 会话/文档/  │ │            │ │
│   │            │ │            │ │ 总结/知识库 │ │            │ │
│   └────────────┘ └────────────┘ └────────────┘ └────────────┘ │
│                                 │                                 │
│                                 ▼                                 │
│   ┌──────────────────────────────────────────────────────────┐   │
│   │              RAGEngine 编排核心 (core/rag_engine.py)          │   │
│   │  ┌──────────────┐   ┌──────────────────────────────────┐  │   │
│   │  │ LangChain LCEL│ → │ Retriever 适配层 (langchain_      │  │   │
│   │  │ 链 (rag_chain)│   │ retriever.py)：召回 → 重排 → 门槛 │  │   │
│   │  └──────────────┘   └──────────────────────────────────┘  │   │
│   │  ┌────────────┐  ┌──────────┐  ┌───────────────────────┐   │   │
│   │  │ Loader     │→│ Section- │→│ Embedder (bge-m3)     │   │   │
│   │  │ / Chunker  │  │ izer     │  └───────────────────────┘   │   │
│   │  └────────────┘  └──────────┘  ┌───────────────────────┐   │   │
│   │                              │ AnswerVerifier / refusal│   │   │
│   └──────────────────────────────┼───────────────────────┘   │   │
└──────────────────────────────────┼──────────────────────────────┘
                                   │
                ┌──────────────────┼──────────────────┐
                ▼                  ▼                  ▼
        ┌──────────────┐   ┌──────────────┐   ┌─────────────────┐
        │ ChromaDB      │   │ SQLite 业务库 │   │ SiliconFlow 云  │
        │ 向量持久化     │   │ smartkb.db   │   │ bge-m3 /        │
        │ data/chroma_db│   │ 历史/总结/对比│   │ Qwen3-Reranker-8B│
        └──────────────┘   └──────────────┘   └─────────────────┘
                                   │
                                   ▼
                          ┌──────────────────┐
                          │ LLM API (OAI 兼容)│
                          │ deepseek-chat 等  │
                          └──────────────────┘
```

一句话：**前端 Streamlit → FastAPI → RAGEngine / LangChain LCEL 链 → ChromaDB 向量库 + SQLite 业务库**；嵌入、重排走 SiliconFlow 云端，LLM 走兼容 OpenAI 协议的服务商。

## 2. 模块职责

| 模块 | 文件 | 职责 |
|------|------|------|
| `DocumentLoader` | `core/document_loader.py` | 结构化解析 PDF/DOCX/MD/TXT/HTML：PDF 按字符 y 坐标聚合成行、按行距中位数还原折行段落、按字号与标题规则识别标题，表格扁平化成文本块并插回阅读顺序；DOCX 按 body 顺序遍历段落与表格；清洗页眉页脚、页码行与目录 |
| `Sectionizer` | `core/sectionizer.py` | 先建章节树（标题层级挂父子，首个标题前内容归入 `(正文)` 根节），再在章节内做滑动窗口切片（默认 500 字 / 50 字重叠）；切片策略标识 `section_window_v1`，切片器版本 `1.0` |
| `RecursiveTextChunker` | `core/chunker.py` | 纯文本回退递归切片（纯文本导入兜底） |
| `Embedder` | `core/embedder.py` | SiliconFlow 云端 OpenAI 兼容嵌入 `Pro/BAAI/bge-m3`，1024 维；维度不匹配上抛 `EmbeddingDimensionMismatchError`（API 层转 409） |
| `ChromaVectorStore` | `core/vector_store.py` | 向量持久化与检索；collection 元数据记录 provider / model / dimension / chunk_strategy / chunker_version |
| `ThesisRetriever` | `core/langchain_retriever.py` | LangChain Retriever 适配层：向量召回 → 语义重排 → 硬证据门槛；产出 `candidates` / `kept` / `rerank_model` / `rerank_degraded` / `evidence_max_score` 等 retrieval 指标 |
| `Reranker` | `core/reranker.py` | SiliconFlow `/v1/rerank` 语义重排（`Qwen/Qwen3-Reranker-8B`）；失败 / 超时降级 `KeywordOverlapReranker` 关键词重排，不抛给上层 |
| `CrossDoc` | `core/cross_doc.py` | 跨文档独立检索通道：意图识别（≥2 个文档标识）+ 按文档分组召回 / 重排 / 合并 |
| `Refusal` | `core/refusal.py` | **拒答判定单一来源**：`REFUSAL_MARKERS`、`looks_refusal`、`classify_refusal`、`refused_by_of`，输出 `refused_by ∈ {gate, answer, none}` |
| `AnswerVerifier` | `core/answer_verifier.py` | 答案校验：引用编号合法性（非法编号剥离并记录）、支撑度（字面二元组重合）、数字核对；产出 `verification` 载荷 |
| `LLMClient` | `core/llm_client.py` | OpenAI 协议兼容 LLM 调用（同步 / 流式） |
| `PromptManager` | `core/prompt_manager.py` | Prompt 模板管理（rag_qa / summarize / no_context 等） |
| `RAGEngine` | `core/rag_engine.py` | 编排核心：文档导入、问答（同步 / 流式）、两道闸分流、事件组装 |
| 历史 / 总结 / 对比服务 | `services/history_service.py`、`summary_service.py`、`compare_service.py` | SQLite 落库：会话历史、章节总结缓存、对比记录 |

## 3. 检索链路（双通道）

### 3.1 单文档通道（默认）

```
User Question
  → Embedder.embed_query（bge-m3, 1024 维）
  → ChromaVectorStore.search（top_k=RETRIEVAL_TOP_K=20）
  → 语义重排 Qwen/Qwen3-Reranker-8B（失败降级关键词重排，rerank_degraded=true）
  → 证据门槛 evidence_min_score=0.35（低于门槛一律丢弃，不凑数）
  → 保留 RERANK_TOP_K=6 条 → 构造 evidence block
  → LangChain LCEL 链 → LLM 流式 / 同步生成
  → AnswerVerifier 校验 citations / 支撑度 / 数字 → verification 事件
```

### 3.2 跨文档独立通道（阶段4.1 A2）

判定入口 `RAGEngine._retrieve` → `detect_cross_doc(question, secondary=cross_doc_secondary_detection)`：

- **触发条件（保守）**：问题里以正则识别出 ≥2 个文档标识（`doc_01` / `doc-3` 等形式，归一化为 `doc_01`）；`cross_doc_secondary_detection` 默认关闭，不做「对比词 + 引号实体」兜底判定，避免误伤单文档问答。
- **分组召回**：按文档分组做向量召回，每篇 `cross_doc_candidates_per_doc=10` 条候选。
- **组内门槛**：按向量相似度过 `compare_vector_min_score=0.30`（注意：不套用单文档 0.35 门槛；0.35 是为「问答是否有可答证据」标定的，单维度探针下重排分不可用）。
- **组内重排**：组内走 `Qwen/Qwen3-Reranker-8B` 语义重排；每篇保留 `cross_doc_per_doc_k=3` 条。
- **组间合并**：按问题请求里的文档顺序合并，使 prompt 证据按文档聚簇，便于模型逐篇对比。
- **回退**：分组通道无任何证据时，自动回退单文档通道；配置开关 `cross_doc_channel_enabled=True`。

跨文档通道的 retrieval 指标带 `cross_doc=true`、`cross_doc_groups`（每篇保留条数）、`cross_doc_docs_requested`、`cross_doc_docs_matched`。

### 3.3 文档导入链路

```
File → DocumentLoader.load → LoadedDocument
     → Sectionizer.chunk_document → List[TextChunk]（章节树 + 章节内滑动窗口，携带锚点元数据）
     → Embedder.embed（SiliconFlow bge-m3, 1024 维）
     → ChromaVectorStore.upsert（元数据记录 provider/model/dimension/chunk_strategy/chunker_version）
```

## 4. 两道闸的职责边界

拒答在代码层面被拆成两条完全不同的路径，判定逻辑统一收敛在 `app/core/refusal.py`：

| | gate_refusal（证据门槛闸） | answer_refusal（答案层拒答，主闸） |
|---|---|---|
| 触发时机 | 检索后证据全部低于 `evidence_min_score=0.35`，证据不送进 prompt | 证据过了门槛、已送进 prompt，但模型依据 prompt 规则在答案开头声明答不了 |
| 是否调用 LLM | 否，直接回拒答话术（不含引用编号） | 是，模型正常生成后由判定器识别 |
| 衡量对象 | 检索片段是否与问题主题相关 | 资料是否覆盖该问题 |
| 判定函数 | `classify_refusal(gate_refused=True, ...)` → `gate` | `looks_refusal(answer)` 按开头 40 字内的 `REFUSAL_MARKERS` 标记词识别 → `answer` |
| 配置口径 | `evidence_min_score=0.35` 为冻结值，不因拒答率调整 | 话术模板由 `no_context_template_mode`（rotate / fixed / random）选择 |

对外暴露：`POST /api/chat` 响应顶层 `refused_by`；`POST /api/chat/stream` 的 `verification` 事件载荷 `refused_by`；取值 `gate` / `answer` / `none`。历史记录兼容读取由 `refused_by_of` 负责（显式字段 → verification.refused_by → no_context / 答案文本推断）。

> 注意：证据门槛闸只决定「检索到的证据送不送进 prompt」，不直接等于拒答；实际起作用的主闸是答案层拒答。

## 5. 缓存策略

### 5.1 章节总结缓存（SQLite `chapter_summaries` 表）

- **缓存键**：`(doc_id, section_id, summary_type, prompt_version, model, collection)` 唯一。
- **内容指纹**：`source_hash = sha256(按序拼接的 chunk 文本 + chunker_version + model + prompt_version)`；命中既有记录且 `source_hash` 一致才标记 `cached=true`，原文 / 切片版本 / 模型 / 提示词任一变化都会指纹失配、重算。
- **强制重算**：`force_refresh=true` 跳过缓存读取并 upsert 覆盖。
- **流式事件**：正常生成 `started → chapter_started×N → chapter_done×N → done`；命中缓存 `started → cache_hit → done`（`chapter_started` / `chapter_done` 携带章节序号、总数、标题、耗时与要点）。
- 章级 / 全文两级 map-reduce：全文总结按章并发（`summary_concurrency=4`），单章超长走分批 map-reduce。

### 5.2 其他持久化

- **会话历史**：问答轮次（问题、答案、citations、retrieval、verification、refused_by、时延）落 SQLite `messages` 表；会话元数据落 `conversations` 表。
- **对比记录**：矩阵、结论、差异点落 `comparisons` 表，列表接口只回摘要字段。
- **向量缓存**：本版本不做 Embedding 结果缓存；高频 QA 缓存属可扩展点。

## 6. chunk 锚点元数据

每个 chunk 携带：`doc_id`、`section_id`、`section_title`、`section_path`、`section_level`、`chunk_index_in_section`、`paragraph_start` / `paragraph_end`、`char_start` / `char_end`、`char_length`、`page_start` / `page_end`、`chunk_strategy`、`chunker_version`、`window_size`、`chunk_overlap`。`char_start` / `char_end` 相对解析后全文 `LoadedDocument.content`，可精确回查原文。

## 7. 设计权衡

### 为什么选 ChromaDB？
- 轻量嵌入式：无需独立服务，文件持久化，部署简单；
- 支持按 source / metadata 过滤；
- 同 API 可平滑迁移到 PostgreSQL + pgvector / Milvus。

### 为什么用 SiliconFlow bge-m3？
- 1024 维向量表达，面向中文与多语言场景；
- OpenAI 兼容协议，走标准 `/v1/embeddings`，客户端与 LLM 侧共用一套协议，切换厂商只需改 Base URL 与模型名；
- 免本地权重与 GPU，后端体积小，普通开发机即可运行；模型版本由服务商侧集中维护。

### 重排为什么必须可降级？
- 语义重排依赖云端 `/v1/rerank`，超时 / 失败不能拖垮整条问答链路；降级为关键词重排后链路仍可出结果，`rerank_degraded=true` 与 `rerank_reason` 留在 retrieval 指标里便于排障与论文对照。

### 云端出网与维度一致性
- 向量化请求会把待切片文本发到 SiliconFlow 云端；本地仅持久化向量与原文副本。合规敏感语料需入库前脱敏或评估出网；LLM 侧仍可接 Ollama 本地模型。
- 每个 collection 元数据记录 provider / model / dimension / chunk_strategy / chunker_version；写入与查询前校验维度，不一致返回 HTTP 409；更换嵌入模型或维度后必须删除旧 collection 重新导入，不可在同一 collection 混写不同维度向量。

### 为什么 Streamlit 而不是 React/Vue？
- 单文件几百行即可上线，适合作品展示与毕设演示；内置 chat / uploader / dataframe 控件；后端解耦后可随时替换为 Next.js / Vue。

## 8. 接口与前端落点

- 问答链路：`POST /api/chat`、`POST /api/chat/stream`（事件序列与字段见 [docs/api.md](api.md) §2）。
- 跨文档对比：`/api/compare` 接口族（发起 / 列表 / 详情），前端「跨文档对比」页。
- 章节总结：`/api/documents/{doc_id}/summaries` 三接口（非流式 / 流式 / 列表），前端「章节总结」页。
- 历史与导出：`/api/conversations` 接口族（新建 / 列表 / PATCH 重命名置顶 / 详情 / 删除 / 导出 md·docx·json），前端「历史与导出」页。
- 评估入口：`make eval`（内部调 `scripts/run_eval.py`，默认数据集 `eval/datasets/eval_qa.jsonl`，可用 `EVAL_DATASET` 覆盖）；其余 make 目标以 `Makefile` 为准。

## 9. 可扩展点

- **混合检索**：BM25 + Vector 互补召回；
- **多模态**：OCR 处理扫描件、CLIP 处理图片；
- **Agent**：RAGEngine 之上叠加工具调用 / 多步推理；
- **缓存**：Redis 缓存 Embedding 与高频 QA；
- **权限**：collection 级 RBAC、文档级敏感词过滤。
