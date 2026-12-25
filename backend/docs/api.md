# API 文档

启动后端后可访问交互式文档：
- Swagger UI: http://localhost:8000/docs
- ReDoc: http://localhost:8000/redoc

后端默认监听 `8000`，前端 Streamlit 默认 `8501`。本文所有字段口径与 `app/config.py`、`app/models/`、各路由文件一致；示例中的数值仅为格式示例，不代表线上实测指标。

## 0. 通用口径

### 0.1 模型与检索口径

| 环节 | 口径 |
|------|------|
| 嵌入模型 | `Pro/BAAI/bge-m3`（SiliconFlow，OpenAI 兼容 `/v1/embeddings`，向量维度 `1024`） |
| 重排模型 | `Qwen/Qwen3-Reranker-8B`（SiliconFlow `/v1/rerank`，`RERANK_TOP_K=6`）；重排失败 / 超时自动降级为关键词重排，检索指标中以 `rerank_degraded=true` 标记 |
| 单文档证据门槛 | `EVIDENCE_MIN_SCORE=0.35`（重排分，冻结值，不因拒答率调整） |
| 跨文档通道向量门槛 | `COMPARE_VECTOR_MIN_SCORE=0.30`（按向量相似度，不套 0.35 门槛） |

### 0.2 拒答口径：两道闸（`refused_by`）

拒答判定的**单一来源**是 `app/core/refusal.py`（`REFUSAL_MARKERS`、`looks_refusal`、`classify_refusal`、`refused_by_of`），其余模块不另立判定逻辑。

- **gate_refusal（证据门槛闸）**：检索后证据全部低于 `evidence_min_score=0.35`，证据不送进 prompt，直接回拒答话术；它只决定「检索到的证据送不送进 prompt」，不直接等于拒答分类。
- **answer_refusal（答案层拒答，主闸）**：证据过了门槛并送进 prompt，但模型依据 prompt 规则在答案开头声明答不了，由 `looks_refusal` 按开头标记词识别。

对外字段统一为 `refused_by ∈ {gate, answer, none}`：
- `POST /api/chat` 响应**顶层**有 `refused_by`；
- `POST /api/chat/stream` 的 `verification` 事件载荷里有 `refused_by`；
- `verification` 同时携带引用编号合法性、支撑度、数字核对结果（见 3.2）。

### 0.3 评估入口

接口本身不提供评测触发端点；本地评测通过 `make eval` 进入，内部调用 `scripts/run_eval.py`，默认数据集 `eval/datasets/eval_qa.jsonl`，可用环境变量 `EVAL_DATASET` 覆盖；其余评测 make 目标以 `Makefile` 为准。

### 0.4 统一错误形式

业务错误返回 HTTP 状态码 + `{"detail": "..."}`；嵌入维度冲突返回 **HTTP 409**，错误信息包含期望维度、实际维度与重建索引建议。

---

## 1. 健康检查

```http
GET /api/health
```

响应示例：

```json
{
  "status": "ok",
  "version": "0.1.0",
  "timestamp": "2026-12-24T10:00:00+00:00",
  "llm_model": "deepseek-chat",
  "embedding_provider": "siliconflow",
  "embedding_model": "Pro/BAAI/bge-m3",
  "embedding_dimension": 1024,
  "embedding_base_url": "https://api.siliconflow.cn/v1",
  "default_collection": "thesis_bge_m3",
  "chunk_strategy": "section_window_v1",
  "chunker_version": "1.0",
  "chunk_size": 500,
  "chunk_overlap": 50,
  "langchain_enabled": true,
  "retrieval_top_k": 20,
  "rerank_top_k": 6,
  "rerank_enabled": true,
  "rerank_model": "Qwen/Qwen3-Reranker-8B",
  "evidence_min_score": 0.35,
  "no_context_template_mode": "rotate"
}
```

> 健康检查不返回、也不展示 Embedding / Rerank API Key 等任何密钥明文。

---

## 2. 对话问答

### 2.1 同步问答

```http
POST /api/chat
Content-Type: application/json
```

请求体（`ChatRequest`）：

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `question` | string | 是 | 用户问题，1~2000 字 |
| `collection` | string | 否 | 知识库名，留空用默认 `thesis_bge_m3` |
| `history` | array | 否 | 对话历史，元素 `{"role": "user\|assistant", "content": "..."}` |
| `stream` | bool | 否 | 必须为 `false`；传 `true` 返回 400，提示改用 `/api/chat/stream` |
| `conversation_id` | string | 否 | 会话 ID；为空时复用 / 新建会话并回传 |
| `session_key` | string | 否 | 客户端稳定标识；未传时由 UA + IP + collection 哈希生成 |

请求示例：

```json
{
  "question": "年假天数是多少？",
  "collection": "thesis_bge_m3",
  "history": [
    {"role": "user", "content": "你好"},
    {"role": "assistant", "content": "你好，有什么可以帮助你？"}
  ],
  "conversation_id": null
}
```

响应体（`ChatResponse`）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `question` | string | 回显问题 |
| `answer` | string | 模型答案（非法引用编号已被剥离） |
| `citations` | array | 引用列表，元素见下表 |
| `no_context` | bool | 是否无有效上下文（旧字段，兼容保留） |
| `collection` | string | 实际知识库名 |
| `verification` | object / null | 答案校验结果，字段见 3.2 |
| `retrieval` | object / null | 召回 / 重排过程指标，字段见 3.2 |
| `conversation_id` | string / null | 本轮写入的会话 ID |
| `refused_by` | string | `gate` / `answer` / `none`，口径见 0.2 |

`citations[]` 元素（`CitationModel`）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `index` | int | 引用编号（1 起，对应答案中 `[来源 X]`） |
| `source` | string | 来源文件名 / chunk 标识 |
| `text_snippet` | string | 片段摘要（前 200 字） |
| `score` | number | 最终排序分（语义重排分；降级时为组合分） |
| `doc_id` | string | 文档标识 |
| `section_title` | string | 所属章节标题 |
| `section_path` | string | 章节路径 |
| `page_start` / `page_end` | int / null | 起止页码 |
| `chunk_id` | string | 片段 ID |
| `vector_score` | number / null | 向量相似度分 |

响应示例：

```json
{
  "question": "年假天数是多少？",
  "answer": "员工入职满 1 年享有 5 天年假 [来源 1]。",
  "citations": [
    {
      "index": 1,
      "source": "hr_policy.md",
      "text_snippet": "入职满 1 年：5 天带薪年假……",
      "score": 0.8732,
      "doc_id": "doc_01",
      "section_title": "休假制度",
      "section_path": "第3章 员工福利 > 3.2 休假",
      "page_start": 12,
      "page_end": 12,
      "chunk_id": "c_000123",
      "vector_score": 0.7102
    }
  ],
  "no_context": false,
  "collection": "thesis_bge_m3",
  "verification": {
    "passed": true,
    "citation_indices": [1],
    "invalid_indices": [],
    "stripped_citations": 0,
    "support_score": 0.62,
    "unsupported_claims": [],
    "notes": [],
    "refused_by": "none"
  },
  "retrieval": {
    "candidates": 20,
    "kept": 6,
    "rerank_model": "Qwen/Qwen3-Reranker-8B",
    "rerank_degraded": false,
    "rerank_reason": "",
    "rerank_latency_ms": 42.5,
    "gate_threshold": 0.35,
    "evidence_max_score": 0.8732,
    "evidence_passed": true
  },
  "conversation_id": "conv_01J8XK",
  "refused_by": "none"
}
```

### 2.2 流式问答（SSE）

```http
POST /api/chat/stream
Content-Type: application/json
```

请求体同 2.1（`stream` 字段不参与）。响应为 `text/event-stream`。

#### 事件序列（顺序固定）

| 序号 | event | data 类型 | 说明 |
|------|-------|-----------|------|
| 1 | `conversation` | JSON 对象 | 本轮会话 ID：`{"conversation_id": "..."}`；历史功能不可用时为空 |
| 2 | `citations` | JSON 数组 | 引用列表（字段同 2.1 `citations[]`） |
| 3 | `retrieval` | JSON 对象 | 本次召回 / 重排过程指标（字段见下） |
| 4 | `delta` | 纯文本（多条） | 增量 token，出现 N 次 |
| 5 | `verification` | JSON 对象 | 答案校验结果 + `refused_by`（字段见下） |
| 6 | `done` | 空 | 结束标志 |
| — | `error` | 纯文本 | 仅在异常时出现，携带错误消息 |

#### `retrieval` 载荷字段

`retrieval.data`（`RetrievalOutcome.metric()`）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `candidates` | int | 向量召回候选数（重排前） |
| `kept` | int | 过门槛后送进 prompt 的证据条数 |
| `rerank_model` | string | 实际重排模型；降级时为 `keyword_overlap` 或 `vector_score` |
| `rerank_degraded` | bool | 是否降级（语义重排失败 / 未启用） |
| `rerank_reason` | string | 降级原因（如 `rerank_error: ...`、`rerank_disabled`） |
| `rerank_latency_ms` | number | 重排耗时（毫秒） |
| `gate_threshold` | number | 本通道生效的门槛值（单文档 0.35；跨文档通道 0.30） |
| `evidence_max_score` | number | 保留证据中的最高分（max_score） |
| `evidence_passed` | bool | 是否有证据通过门槛 |
| `cross_doc` | bool | 仅跨文档通道出现：是否走了分组召回通道 |
| `cross_doc_groups` | object | 仅跨文档通道：每篇文档保留条数，如 `{"doc_01": 3, "doc_03": 2}` |
| `cross_doc_docs_requested` | array | 仅跨文档通道：问题中识别到的文档标识列表 |
| `cross_doc_docs_matched` | array | 仅跨文档通道：实际命中证据的文档标识列表 |

#### `verification` 载荷字段

`verification.data`（`AnswerVerifier.metric()` + `refused_by`）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `passed` | bool | 引用合法、有引用且支撑度达标的总体结论 |
| `citation_indices` | array | 答案中出现且合法的引用编号 |
| `invalid_indices` | array | 答案中出现但上下文不存在的非法编号 |
| `stripped_citations` | int | 被剥离的非法引用编号个数 |
| `support_score` | number | 答案正文字面二元组被引用片段覆盖比例（0~1） |
| `unsupported_claims` | array | 在所有引用片段中找不到出处的论断（数字等） |
| `notes` | array | 校验备注（如 `no_citation` / `low_support` / `invalid_citations_stripped` / `unsupported_claims` / `no_evidence_refusal`） |
| `refused_by` | string | `gate` / `answer` / `none`，口径见 0.2 |

SSE 帧示例：

```
event: conversation
data: {"conversation_id": "conv_01J8XK"}

event: citations
data: [{"index": 1, "source": "hr_policy.md", "score": 0.8732, "doc_id": "doc_01"}]

event: retrieval
data: {"candidates": 20, "kept": 6, "rerank_model": "Qwen/Qwen3-Reranker-8B", "rerank_degraded": false, "gate_threshold": 0.35, "evidence_max_score": 0.8732, "evidence_passed": true}

event: delta
data: 员工

event: delta
data: 入职

event: verification
data: {"passed": true, "citation_indices": [1], "invalid_indices": [], "stripped_citations": 0, "support_score": 0.62, "unsupported_claims": [], "notes": [], "refused_by": "none"}

event: done
data:
```

---

## 3. 跨文档对比（`/api/compare`）

> 问答链路里的跨文档独立通道（问题中出现 ≥2 个文档标识时触发）见 [docs/architecture.md](architecture.md) §3.2；本节为对比矩阵专用接口族。

### 3.1 发起对比

```http
POST /api/compare
Content-Type: application/json
```

请求体（`CompareRequest`）：

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `doc_ids` | array[string] | 是 | 参与对比的文档 id，数量 2~`COMPARE_MAX_DOCS`（上限 4） |
| `dimensions` | array[string] | 否 | 对比维度；缺省用默认维度「研究目标,关键技术,评价指标,主要结果,局限性」 |
| `collection` | string | 否 | 知识库名，留空用默认 |
| `question` | string | 否 | 补充对比问题 |

请求示例：

```json
{
  "doc_ids": ["doc_01", "doc_03"],
  "dimensions": ["研究目标", "主要结果"],
  "collection": "thesis_bge_m3",
  "question": "两篇文档的研究路线有何不同？"
}
```

响应（对比结果，`CompareResult`）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `matrix` | array | 维度行，元素 `{"dimension": "...", "cells": [{"doc_id", "dimension", "found", "text", "citations", "note"}]}` |
| `conclusion` | string | 总结论 |
| `differences` | array[string] | 主要差异点列表 |

错误：`doc_ids` 数量越界 → 400；文档不存在 → 404；LLM 结构化输出解析失败 → 502（含 `raw_snippet`）。

### 3.2 最近对比列表

```http
GET /api/compare?limit=20
```

- 查询参数：`limit`（1~`HISTORY_MAX_PAGE_SIZE=100`，默认 20）。
- 响应：`{"items": [{"id", "doc_ids", "dimensions", "question", "created_at"}], "count": n}`，仅含摘要字段，不含完整结果。

### 3.3 对比详情

```http
GET /api/compare/{comparison_id}
```

响应为 3.1 中保存的完整对比结果；记录不存在或文档缺失 → 404。

---

## 4. 文档管理

### 4.1 上传文件

```http
POST /api/documents/upload
Content-Type: multipart/form-data
```

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `files` | file[] | 是 | 多文件上传，支持 PDF / DOCX / MD / TXT / HTML；单文件上限 `MAX_UPLOAD_SIZE_MB=50` |
| `collection` | string（form） | 否 | 知识库名，留空用默认 |

响应：`IngestResultModel` 数组，逐文件返回：

```json
[
  {
    "filename": "doc_01.pdf",
    "source": "data/uploads/doc_01.pdf",
    "num_chunks": 128,
    "collection": "thesis_bge_m3",
    "success": true,
    "error": null
  }
]
```

### 4.2 导入纯文本

```http
POST /api/documents/ingest-text
Content-Type: application/json
```

请求体：

```json
{
  "text": "员工年假满一年享 5 天带薪年假。",
  "source": "hr_policy",
  "collection": "thesis_bge_m3",
  "metadata": {"version": "2024"}
}
```

响应为单个 `IngestResultModel`（字段同 4.1）。

### 4.3 已上传文件列表

```http
GET /api/documents/list
```

响应：

```json
{"files": [{"filename": "doc_01.pdf", "size_kb": 218.4, "path": "data/uploads/doc_01.pdf"}], "count": 1}
```

---

## 5. 知识库管理

### 5.1 列出所有 collection

```http
GET /api/knowledge/collections
```

响应：`{"collections": [{"name": "thesis_bge_m3", "chunk_count": 512}]}`。

### 5.2 删除整个 collection

```http
DELETE /api/knowledge/collections/{name}
```

删除成功：`{"status": "ok", "deleted": "thesis_bge_m3"}`；不存在 / 删除失败 → 404。

### 5.3 按来源删除片段

```http
DELETE /api/knowledge/collections/{name}/source?source=data/uploads/doc_01.pdf
```

响应：`{"status": "ok", "deleted_chunks": 128, "collection": "thesis_bge_m3", "source": "data/uploads/doc_01.pdf"}`。

---

## 6. 章节总结（`/summaries`）

> 阶段3 功能线之一：章级 / 全文 map-reduce 总结，结果按内容哈希缓存到 SQLite。

### 6.1 生成总结（非流式）

```http
POST /api/documents/{doc_id}/summaries
Content-Type: application/json
```

请求体（`SummaryRequest`）：

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `scope` | string | 是 | `chapter`（章级）或 `document`（全文级，两级 map-reduce） |
| `section_id` | string | 条件必填 | 章级总结必填：`metadata.section_id` 或章节标题前缀（如「第6章」） |
| `collection` | string | 否 | 知识库名，留空用默认 |
| `force_refresh` | bool | 否 | 强制重算并覆盖缓存 |

响应（`SummaryOut`）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `doc_id` | string | 文档标识 |
| `scope` | string | `chapter` / `document` |
| `section_id` | string / null | 章节标识 |
| `title` | string | 章节 / 全文标题 |
| `summary` | string | 总结正文 |
| `key_points` | array | 要点列表，元素 `{"content", "citations": [...]}` |
| `citations` | array | chunk 级引用锚点 |
| `model` | string | 生成所用模型 |
| `prompt_version` | string | 提示词版本（参与缓存键） |
| `cached` | bool | 是否命中缓存 |
| `created_at` | string | 记录时间 |

文档不存在 → 404；参数非法 → 400。

### 6.2 流式生成总结（SSE）

```http
POST /api/documents/{doc_id}/summaries/stream
Content-Type: application/json
```

请求体同 6.1。事件序列：

| 场景 | 事件序列 |
|------|----------|
| 正常生成 | `started` → `chapter_started`×N → `chapter_done`×N → `done` |
| 命中缓存 | `started` → `cache_hit` → `done` |
| 失败 | `error`（载荷 `{"code": 400\|404\|500, "message": "..."}`） |

事件载荷：

| event | 载荷 |
|-------|------|
| `started` | `{"doc_id", "scope", "collection"}` |
| `chapter_started` | `{"index", "total", "title"}` |
| `chapter_done` | `{"index", "total", "title", "elapsed_ms", "key_points"}` |
| `cache_hit` | `{"doc_id", "scope"}` |
| `done` | 完整 `SummaryOut`（与 6.1 响应体一致） |

### 6.3 读取已缓存总结列表

```http
GET /api/documents/{doc_id}/summaries?scope=chapter&collection=thesis_bge_m3
```

- 查询参数：`scope`（可选，`chapter` / `document`；传其他值 → 400）、`collection`（可选）。
- 响应：`SummaryOut` 数组。

---

## 7. 会话历史与导出（`/api/conversations`）

### 7.1 新建会话

```http
POST /api/conversations
Content-Type: application/json
```

请求体：`{"title": null, "collection": "thesis_bge_m3"}`（`title` 留空写「新对话」）。响应为会话对象：`{"id", "title", "collection", "user_id", "pinned", "created_at", "updated_at"}`，状态码 201。

### 7.2 会话列表

```http
GET /api/conversations?query=&page=1&page_size=20&collection=
```

| 查询参数 | 类型 | 说明 |
|----------|------|------|
| `query` | string | 标题 / 消息正文模糊关键词 |
| `page` | int | 页码，默认 1 |
| `page_size` | int | 每页条数，默认 `HISTORY_PAGE_SIZE=20`，上限 `HISTORY_MAX_PAGE_SIZE=100` |
| `collection` | string | 按知识库过滤 |

排序：置顶优先（`pinned DESC`），其次最近更新在前。响应：

```json
{
  "items": [{"id": "conv_01J8XK", "title": "年假政策", "collection": "thesis_bge_m3", "pinned": false, "created_at": "...", "updated_at": "..."}],
  "total": 1,
  "page": 1,
  "page_size": 20
}
```

### 7.3 重命名 / 置顶会话（PATCH）

```http
PATCH /api/conversations/{id}
Content-Type: application/json
```

请求体（`ConversationPatchRequest`），`title` / `pinned` 均可选，只传需要更新的字段：

```json
{"title": "年假与休假制度", "pinned": true}
```

- `title`：1~80 字；空串 / 纯空白 / 超长 → 400；
- 会话不存在 → 404；
- 响应为更新后的会话对象。

> 该 PATCH 重命名 / 置顶接口已在 `app/api/routes_conversations.py` 落地。

### 7.4 会话详情

```http
GET /api/conversations/{id}
```

响应为会话对象 + `messages` 数组（按 `turn_index` 升序，含 role / content / citations / retrieval / verification / refused_by 等落库字段）；不存在 → 404。

### 7.5 删除会话

```http
DELETE /api/conversations/{id}
```

连带删除会话下全部消息；成功返回 204，不存在 → 404。

### 7.6 导出会话

```http
GET /api/conversations/{id}/export?format=md
```

| 查询参数 | 取值 | 说明 |
|----------|------|------|
| `format` | `md` / `docx` / `json` | 导出格式，默认 `md` |

响应为文件流，`Content-Disposition` 携带文件名（中文文件名按 RFC 5987 编码）；格式非法 → 400，会话不存在 → 404。

---

## 8. cURL 完整示例

```bash
# 1. 健康检查
curl http://localhost:8000/api/health

# 2. 导入文本
curl -X POST http://localhost:8000/api/documents/ingest-text \
  -H "Content-Type: application/json" \
  -d '{"text":"员工年假 5 天","source":"hr","collection":"thesis_bge_m3"}'

# 3. 同步提问
curl -X POST http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"年假天数？","collection":"thesis_bge_m3"}'

# 4. 流式提问（SSE）
curl -N -X POST http://localhost:8000/api/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"question":"doc_01 和 doc_03 的主要区别？","collection":"thesis_bge_m3"}'

# 5. 章节总结（流式）
curl -N -X POST http://localhost:8000/api/documents/doc_01/summaries/stream \
  -H "Content-Type: application/json" \
  -d '{"scope":"document","collection":"thesis_bge_m3"}'

# 6. 重命名会话（PATCH）
curl -X PATCH http://localhost:8000/api/conversations/conv_01J8XK \
  -H "Content-Type: application/json" \
  -d '{"title":"年假与休假制度"}'
```

---

## 9. 融合期新增接口（P0，2026-12-25）

> 完整字段与示例见仓库根 `docs/00_前后端接口契约_v1.md` 与 `docs/backend-migration.md`。本节只做索引，避免本文档与实现脱节。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/stats/overview` | 首页统计：documents / chapters / chunks / unsupported_claims / citation_coverage / recent_documents |
| GET | `/api/documents` | 文档注册表列表，支持 `query / file_type / status / collection / page / page_size` |
| GET | `/api/documents/{doc_id}` | 文档详情（含 `chapter_count / chunk_strategy / parser`） |
| GET | `/api/documents/{doc_id}/chapters` | 章节树（由 chunk metadata 的 `section_id` 聚合，含 `has_summary/summary`） |
| GET | `/api/documents/{doc_id}/file` | 原始文件内联返回，支持 Range（206）；不存在 404 |

SSE 扩展：`POST /api/chat/stream` 的 `steps` 事件含 7 个固定 id：`intent/recall/section/rerank/crosscheck/conflict/compose`；`elapsed_ms` 为实测值，未埋点步骤为 `null`。

`steps` 为两段式回填：第一段在检索阶段实时下发（crosscheck/conflict/compose 的 `elapsed_ms` 为 `null`）；第二段在 `verification` 之后补发回填帧，同 id 覆盖更新生成后三步的实测耗时。两帧字段结构一致（id/label/detail/elapsed_ms/status 不变），前端按 `id` upsert 渲染；真测不到的耗时仍传 `null`，不造假。

未实现（P1/P2，见契约 §8）：`upload-async` 与任务进度、`reparse`、`DELETE /api/documents/{id}`、对比差异卡与对齐度、会话批量操作与统一导出（含 PDF）。
