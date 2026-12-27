# 文溯 WenSu 后端迁移与 P0 落地报告

> 日期：2026-12-25　范围：`F:\project\Wensu\backend`（后端）+ 本报告
> 源项目（只读）：`F:\project\smartkb-rag`　契约：`docs/00_前后端接口契约_v1.md`
> 验证解释器：旧项目 venv `F:\project\smartkb-rag\.venv\Scripts\python.exe`（Python 3.10.20，依赖已装好），未在新目录重建 venv。

---

## 1. 迁移清单

### 1.1 已复制到 `backend/`

| 来源 | 说明 |
|---|---|
| `app/` | 全部后端源码（api / core / models / services / utils） |
| `tests/` | pytest 用例（已删除 Streamlit 页面测试，见 §1.3） |
| `prompts/` | 提示词模板 6 个 |
| `eval/` | 评测集、指标脚本与历史评测结果（约 9 MB，原样保留） |
| `scripts/` | 导入 / 冒烟 / 校验 / 评测脚本 |
| `docs/` | `api.md`、`architecture.md`、`deployment.md` |
| `Makefile`、`pytest.ini`、`requirements.txt`、`requirements-dev.txt`、`LICENSE` | 构建与依赖清单 |
| `README.md` | 原样另存为 `README.smartkb.md`；新 `README.md` 只写本仓库运行方式 |
| `.env` | 复制到 `backend/.env`（含本机真实密钥）；已被根 `.gitignore` 第 16 行 `.env` 忽略，`git status` 不显示 |
| `.env.example` | 一并复制，补充了 `APP_DB_PATH` 同时存放文档注册表的注释 |

### 1.2 明确排除（未复制）

- `.venv/`、`.git/`、`data/`（在新目录仅建空 `data/uploads`、`data/chroma_db`、`data/app`，各保留 `.gitkeep`）、`logs/`、`.pytest_cache/`、`pytest-cache-files-*/`、`.coverage`、`frontend/`（旧 Streamlit 前端按要求废弃）。
- 运行期产生的 `__pycache__/`、`.pytest_cache/` 已清理。
- 新目录另建 `data/logs/.gitkeep` 占位（日志目录被 gitignore）。

### 1.3 删除的测试

- 删除 `tests/test_frontend_pages.py`：该文件测 Streamlit `frontend/pages/` 渲染，前端废弃后无意义。
- 该文件含 **5 条用例**（1 个 parametrize ×3 + 2 个普通用例）。
- 全量检索 `tests/` 确认：除该文件外，没有任何测试 import `frontend.*`、引用 `pages/` 或 `.streamlit`。

### 1.4 迁移后目录要点

```
backend/
├── app/            # api 路由 / core 引擎 / services / models / utils
├── tests/         # 293 条用例（离线，LLM/嵌入/向量库均 mock）
├── prompts/ eval/ scripts/ docs/
├── data/{uploads,chroma_db,app}/   # 运行期数据，gitignore，仅 .gitkeep
├── .env .env.example README.md README.smartkb.md Makefile pytest.ini requirements*.txt LICENSE
```

---

## 2. 测试基线

| 阶段 | 收集用例 | 通过 | 跳过 | 失败 | 说明 |
|---|---:|---:|---:|---:|---|
| 源项目 `smartkb-rag`（迁移前） | 282 | — | — | — | 含待删的 5 条 Streamlit 页面用例 |
| 新目录迁移后、加功能前（基线） | 277 | 277 | 0 | 0 | 282 − 5（删前端测试） |
| 本次 P0 完成后 | 293 | 293 | 0 | 0 | 新增 16 条（见 §5） |

- 命令：`F:\project\smartkb-rag\.venv\Scripts\python.exe -m pytest -q`（在 `backend/` 目录下）。
- 无网络类用例被 skip/xfail；当前 0 跳过、0 失败。
- 唯一告警：starlette `anyio.abc.BlockingPortal` DeprecationWarning（依赖版本自带，与本次改动无关）。

---

## 3. P0 落地说明

### 3.1 `GET /api/stats/overview` ✅

路由：`app/api/routes_stats.py`，统计口径在 `app/services/registry_service.py::overview`。

| 字段 | 数据来源 |
|---|---|
| `documents` | SQLite `documents` 注册表行数 |
| `chapters` | 注册表 `chapters` 之和；回填行按向量库 metadata 中不同 `section_id` 计数 |
| `chunks` | Chroma 各 collection `count()` 之和（向量库真值，不用注册表估算） |
| `unsupported_claims` | `messages` 表中 `role='assistant'`、`retrieval_meta_json.verification.passed == false` 的条数；无历史为 0 |
| `citation_coverage` | 有引用（`citations_json` 非空）的 assistant 轮次 / 有答案的 assistant 轮次；无历史返回 `null` |
| `recent_documents` | 注册表按 `uploaded_at` 倒序前 5 条 |

空库实测返回：
```json
{"documents":0,"chapters":0,"chunks":0,"unsupported_claims":0,"citation_coverage":null,"recent_documents":[]}
```

### 3.2 文档注册表（SQLite 新表）✅

**DDL**（`app/db.py` 的 `_SCHEMA_SQL`，`CREATE TABLE IF NOT EXISTS`，未 drop 重建）：

```sql
CREATE TABLE IF NOT EXISTS documents (
    doc_id            TEXT PRIMARY KEY,
    filename          TEXT NOT NULL DEFAULT '',
    doc_name          TEXT NOT NULL DEFAULT '',
    file_type         TEXT NOT NULL DEFAULT '',
    size_bytes        INTEGER,
    pages             INTEGER,
    words             INTEGER,
    chapters          INTEGER NOT NULL DEFAULT 0,
    chunks            INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'pending',
    stage             TEXT NOT NULL DEFAULT '',
    progress          INTEGER NOT NULL DEFAULT 0,
    collection        TEXT NOT NULL DEFAULT '',
    summary_one_line  TEXT,
    uploaded_at       TEXT,
    indexed_at        TEXT,
    error             TEXT
);
```

- 迁移机制：沿用本项目既有 `schema_migrations` 版本表 + `SCHEMA_VERSION`（本次 `3.1 → 3.2`），**未使用** `PRAGMA user_version`（任务提示中的说法与代码实际机制不一致；实际库结构由 `CREATE TABLE IF NOT EXISTS` 幂等建表，老库启动时自动补建 `documents` 表，无数据重建）。
- 写入时机：
  - `POST /api/documents/upload`：`engine.ingest_file` 成功后 upsert（`chunks=num_chunks`、`chapters=num_sections`、`pages=doc.page_count`、`status=indexed`、`stage=index`、`progress=100`）；失败写 `status=failed` + `error`。
  - `POST /api/documents/ingest-text`：同样 upsert（文本入库 `chapters=0`、`pages=null`）。
- 回填（幂等）：注册表为空或缺行时，`list / detail / chapters / overview` 调用前先 `backfill_from_vector_store(engine)`，从 Chroma metadata 按 `doc_id`（兜底 `filename/source`）聚合片段数、章节数、页数，已存在的行不重复插入。
- 字段口径：`file_type` 为扩展名去点（pdf/docx/md/txt/html）；`words` 当前恒 `null`（解析器未统计词数，见 §6 待办）；`summary_one_line` 当前未回填（见 §6）。

### 3.3 文档域接口 ✅

路由均在 `app/api/routes_documents.py`（既有 `/list`、`/indices`、`/upload`、`/ingest-text` 路径与响应字段保持不变）：

| 接口 | 说明 |
|---|---|
| `GET /api/documents` | 分页 + `query / file_type / status / collection` 过滤；响应 `{items, total, page, page_size}` |
| `GET /api/documents/{doc_id}` | DocumentSummary + `chapter_count` + `chunk_strategy` + `parser`（`pdfplumber@0.11.4` / `python-docx@1.1.2` / `plain-text-parser`） |
| `GET /api/documents/{doc_id}/chapters` | 按 metadata `section_id` 聚合章节：`section_id / title / level / page_start / page_end / char_count / chunk_count / has_summary / summary`；`has_summary/summary` 读 `SummaryService.list_summaries(scope=chapter)` 缓存，无缓存 `has_summary=false, summary=null` |
| `GET /api/documents/{doc_id}/file` | `FileResponse` inline，`Content-Disposition: inline; filename*=UTF-8''<percent-encoded>`；支持 `Range`（`bytes=start-end`，命中返回 206 + `Content-Range`/`Content-Length`）；文件不存在 404；路径穿越双重校验 |

章节聚合优先用注册表 + chunk metadata；注册表缺行时实时从 Chroma metadata 聚合，不引入新存储。

### 3.4 SSE `steps` 事件 ✅（部分埋点，未埋点步骤如实置 null）

- 位置：`app/api/routes_chat.py`，插在 `citations` 之后、`retrieval` 之前；既有事件名与顺序 `conversation → citations → retrieval → delta → verification → done` 不变。
- 7 个固定 id：`intent / recall / section / rerank / crosscheck / conflict / compose`，前端只按 id 绑定。
- 实测埋点（来自 retrieval metric，禁止随机/估算）：

| 步骤 | elapsed_ms 来源 |
|---|---|
| `intent` | 引擎 `_retrieve` 内对 `detect_cross_doc` 计时（仅跨文档通道触发时有值，否则 `null`） |
| `recall` | 嵌入 + 向量召回耗时（`RetrievalOutcome.recall_latency_ms`，`retrieve_with_meta` / `grouped_search` 内 `perf_counter` 埋点） |
| `section` | 当前链路无独立章节定位阶段 → `null` |
| `rerank` | 重排耗时（既有 `rerank_latency_ms`） |
| `crosscheck` | 问答链路无独立交叉验证阶段 → `null` |
| `conflict` | 问答链路无独立冲突判定阶段 → `null` |
| `compose` | 生成阶段未在路由层单独埋点 → `null`（首 token 耗时仍按既有口径写入历史 `first_token_ms`） |

- `detail` 数字取自真实指标：`recall` 用 `candidates`，`rerank` 用 `kept` / `evidence_max_score`。
- 无证据拒答时，`crosscheck / conflict / compose` 标 `status=skipped`。
- 注意：非 LangChain 回退链路（引擎未构造 chain）不发 `retrieval` 事件，因而也不下发 `steps`；生产默认 `langchain_enabled=true`，走 LCEL 链路。

### 3.5 新增 pytest ✅

不依赖外网：tmp_path SQLite + monkeypatch 向量库/嵌入替身。

| 文件 | 用例数 | 覆盖 |
|---|---:|---|
| `tests/test_documents_registry.py` | 6 | 注册表 upsert/get/分页/筛选、幂等回填、overview 统计、章节聚合 |
| `tests/test_documents_api.py` | 7 | 空库 200 + 空数组、入库后列表/详情/章节/文件、文件 404、上传后下载 200、overview |
| `tests/test_steps_event.py` | 3 | 固定 7 id、null 计时不编造、指标进 detail、拒答 skipped、事件位置 `citations→steps→retrieval` |

---

## 4. 启动实测记录（uvicorn :8011）

命令（后台起，验证后已关闭）：

```powershell
cd F:\project\Wensu\backend
F:\project\smartkb-rag\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8011
```

| 接口 | 状态码 | 关键返回 |
|---|---:|---|
| `GET /api/health` | 200 | `status=ok`，模型/维度/切片策略/重排门槛齐全，不泄露密钥 |
| `GET /api/stats/overview` | 200 | 空库 `documents=0, chapters=0, chunks=0, unsupported_claims=0, citation_coverage=null, recent_documents=[]` |
| `GET /api/documents` | 200 | `items=[], total=0, page=1, page_size=20` |
| `GET /api/documents/{doc_id}` | 200 | 含 `chapter_count / chunk_strategy / parser` |
| `GET /api/documents/{doc_id}/chapters` | 200 | `{doc_id, items:[...]}`；无章节锚点时 `items=[]` |
| `GET /api/documents/{doc_id}/file` | 200 | `Content-Disposition: inline; filename*=UTF-8''...`；`Range: bytes=0-9` → **206**，`Content-Range: bytes 0-9/89` |
| `GET /api/documents/{缺失 id}/file` | 404 | `{"detail":"原始文件不存在"}` |

冒烟入库两条（`rag_intro.md`、`答辩须知.txt`）后复测：`overview` 返回 `documents=2, chapters=1, chunks=2, recent_documents=[...]`；测试产生的 `data/` 数据已清理，仅保留 `.gitkeep`。

---

## 5. 给前端的联调说明

### 5.1 DocumentSummary（`GET /api/documents` 列表项 / `GET /{doc_id}` 详情）

```json
{
  "doc_id": "16aa83fe6bdb",
  "doc_name": "答辩须知.txt",
  "filename": "答辩须知.txt",
  "file_type": "txt",
  "size_bytes": 89,
  "pages": 1,
  "words": null,
  "chapters": 1,
  "chunks": 1,
  "status": "indexed",
  "stage": "index",
  "progress": 100,
  "collection": "thesis_bge_m3",
  "summary_one_line": null,
  "uploaded_at": "2026-12-25T11:44:42+08:00",
  "indexed_at": "2026-12-25T11:44:42+08:00",
  "error": null
}
```

详情额外字段：`chapter_count`、`chunk_strategy`（如 `section_window_v1`）、`parser`。

### 5.2 章节项（`GET /api/documents/{doc_id}/chapters`）

```json
{
  "doc_id": "16aa83fe6bdb",
  "items": [
    {
      "section_id": "root",
      "title": "(正文)",
      "level": 0,
      "page_start": 1,
      "page_end": 1,
      "char_count": 29,
      "chunk_count": 1,
      "has_summary": false,
      "summary": null
    }
  ]
}
```

### 5.3 首页统计（`GET /api/stats/overview`）

```json
{
  "documents": 2,
  "chapters": 1,
  "chunks": 2,
  "unsupported_claims": 0,
  "citation_coverage": null,
  "recent_documents": [ { "doc_id": "16aa83fe6bdb", "doc_name": "答辩须知.txt" } ]
}
```

- `citation_coverage` 为 `null` 时前端显示 `—`（不要按 0 渲染）。
- `recent_documents` 最多 5 条，字段同 DocumentSummary。

### 5.4 SSE `steps` 帧（`POST /api/chat/stream`）

事件顺序固定：`conversation → citations → steps → retrieval → delta×N → verification → done`。

```
event: steps
data: [
  {"id":"intent",    "label":"解析问题意图", "detail":"判定单文档问答 / 跨文档比对意图", "elapsed_ms": null,  "status":"done"},
  {"id":"recall",    "label":"全文向量检索", "detail":"召回 20 个候选片段",   "elapsed_ms": 60.0,  "status":"done"},
  {"id":"section",   "label":"按章节结构定位", "detail":"按章节路径聚合候选片段", "elapsed_ms": null,  "status":"done"},
  {"id":"rerank",    "label":"重排模型精排", "detail":"过门槛保留 4 段，最高相关得分 0.82", "elapsed_ms": 90.0, "status":"done"},
  {"id":"crosscheck","label":"交叉验证",     "detail":"证据逐项与原文比对",   "elapsed_ms": null,  "status":"done"},
  {"id":"conflict",  "label":"冲突判定",     "detail":"多文档结论一致性判定", "elapsed_ms": null,  "status":"done"},
  {"id":"compose",   "label":"生成答案",     "detail":"逐句绑定原文片段并标注页码", "elapsed_ms": null, "status":"done"}
]
```

- `elapsed_ms` 为数字或 `null`；`null` 表示该步骤本期未埋点，前端显示 `—`，不要补默认值。
- 拒答帧里 `crosscheck / conflict / compose` 的 `status` 为 `skipped`。
- 帧中文不转义（`ensure_ascii=False`）；`steps` 为 JSON 数组帧。

### 5.5 三条联调提醒

1. **字段名/嵌套结构不要改**：`doc_id / doc_name / filename / file_type / size_bytes / pages / words / chapters / chunks / status / stage / progress / collection / summary_one_line / uploaded_at / indexed_at / error` 与契约一一对应；`words`、`summary_one_line` 可能为 `null`，前端要容忍。
2. **空态必须可读**：新库无文档时 `/api/documents`、`/chapters`、`recent_documents` 返回 200 + 空数组，`citation_coverage=null`；接口失败也要退化为空态，不白屏。
3. **原文文件走 `/file` 接口**：iframe `src="/api/documents/{doc_id}/file"` 即可，后端已处理中文名 RFC 5987 编码与 Range 分片；不要在前端二次拼文件名或重新上传。

---

## 6. 未完成项与原因（P1/P2，不在本期 P0）

| 项 | 状态 | 原因 / 说明 |
|---|---|---|
| `POST /upload-async`、`GET /tasks/{id}`、任务 SSE 进度、`reparse`、`DELETE /api/documents/{doc_id}` | ❌ 未做 | 契约标注 P1；本期只做同步上传入库与注册表落库 |
| `summary_one_line` 回填 | ⚠️ 未接 | 注册表写入时未读全文级摘要缓存；详情/章节摘要仍走既有 `/summaries` 接口 |
| `words` 词数 | ⚠️ 恒 null | 解析器当前只给页数/章节，未统计中文词数；需解析侧补字段 |
| `compose / section / crosscheck / conflict` 耗时 | ⚠️ null | 链路无独立阶段埋点；按契约要求未编造数值，后续在生成/校验处补 timer |
| 对比域 `difference_cards / alignment_score`、会话 `batch / export`、PDF 导出 | ❌ 未做 | 契约 P2；本期不动既有对比/历史接口字段 |
| `requirements.txt` 中的 `streamlit==1.39.0` | ⚠️ 保留未删 | 前端已废弃，但为不改动既有安装口径暂留；P1 清理时一并移除（`requests` 仍被其他链路使用） |
| `scripts/start_all.*`、`stop_all.*` | ⚠️ 保留 | 脚本仍启动旧 Streamlit 前端，已废弃未删；P1 清理 |
| 根 `.gitignore` 的 `data/**/.gitkeep` 否定规则 | ⚠️ 未生效 | 规则用父目录排除后无法再包含子目录内文件；本次按约束未改动根 `.gitignore`，数据目录本身已被正确忽略 |
| 旧 venv 重建 / 依赖锁定复核 | ⚠️ 未做 | 本期复用旧 venv 验证；新 venv 安装（chromadb 等较慢）留待部署阶段 |

## 7. 硬约束自查

- 写入范围：仅 `backend/` 与本报告；未碰 `frontend/`、根 `README.md`，未改 `F:\project\smartkb-rag`（只读）。
- 未引入新增大依赖：未装 PDF/reportlab、Celery、SQLAlchemy。
- 既有接口路径与字段语义未改，只新增字段（详情 `chapter_count/chunk_strategy/parser`）与新路径（`/api/stats/overview`、`/api/documents` 列表/详情/章节/文件）。
- 所有“跑通”结论均有命令输出或 HTTP 响应为证（§2、§4）；失败项已在 §6 如实标注。
