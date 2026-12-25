# 📚 SmartKB - 企业级智能知识库助手

> 基于 RAG（Retrieval-Augmented Generation）架构的对话式知识库系统
> 支持多格式文档导入 · 向量化检索 · 语义重排 · 引用溯源 · 流式问答 · 多知识库 · 章节总结 · 跨文档对比 · 历史与导出

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688.svg)](https://fastapi.tiangolo.com/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.39-FF4B4B.svg)](https://streamlit.io/)
[![ChromaDB](https://img.shields.io/badge/ChromaDB-0.5-orange.svg)](https://www.trychroma.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## ✨ 项目亮点

- **🚀 端到端 RAG 流水线**：文档解析 → 章节切片 → 嵌入 → 向量库 → 检索 → 语义重排 → LLM 生成，关键节点全部模块化、可单独替换。
- **🇨🇳 中文优化**：章节树 + 章节内滑动窗口切片（默认 500 字窗口 / 50 字重叠）；嵌入使用 SiliconFlow 云端 `Pro/BAAI/bge-m3`（1024 维，OpenAI 兼容接口）。
- **🔀 双通道检索**：单文档问答走「向量召回 → 语义重排 → 证据门槛」；问题中出现 ≥2 个文档标识时走跨文档独立通道（按文档分组召回 → 组内重排 → 组间合并），不套用单文档门槛；无证据自动回退单文档路径。
- **🛡️ 两道闸分离的拒答体系**：证据门槛闸（`evidence_min_score=0.35`，只决定证据是否送进 prompt）与答案层拒答闸（模型基于 prompt 规则输出拒答话术）分开判定，`refused_by ∈ {gate, answer, none}` 贯穿响应与 SSE 事件。
- **📎 引用溯源**：答案附带 `[来源 X]` 标注与原文片段，答案校验器核对引用编号合法性、支撑度与数字核对。
- **⚡ 流式输出**：基于 SSE（Server-Sent Events）的流式问答与章节总结进度推送。
- **🧪 完整测试与评估**：pytest 单元 & 集成测试；评估中心通过 `make eval` 跑检索与答案指标。

## 📐 架构一句话

**前端 Streamlit（:8501）→ FastAPI（:8000）→ RAGEngine / LangChain LCEL 链 → ChromaDB 向量库 + SQLite 业务库**；嵌入与重排走 SiliconFlow 云端，LLM 走兼容 OpenAI 协议的服务商（DeepSeek / 通义千问 / 智谱 / Ollama 均可）。

分层图与链路细节见 [docs/architecture.md](docs/architecture.md)。

## 🧭 模型口径（与 `app/config.py`、`.env.example` 一致）

| 环节 | 模型 / 实现 | 服务商与口径 |
|------|------------|--------------|
| 嵌入（Embedding） | `Pro/BAAI/bge-m3` | SiliconFlow，OpenAI 兼容 `/v1/embeddings`，向量维度 **1024**（`EMBEDDING_DIMENSION=1024`） |
| 重排（Rerank） | `Qwen/Qwen3-Reranker-8B` | SiliconFlow `/v1/rerank`，`RERANK_TOP_K=6`；重排失败 / 超时自动降级为关键词重排，响应中以 `rerank_degraded=true` 标记 |
| LLM | `deepseek-chat`（可配置） | 兼容 OpenAI 协议，`LLM_BASE_URL` / `LLM_MODEL` 可切换 |

> 配置数值均以 `app/config.py` 为准：向量召回候选 `RETRIEVAL_TOP_K=20`，重排后保留 `RERANK_TOP_K=6`，证据门槛 `EVIDENCE_MIN_SCORE=0.35`，对比场景向量门槛 `COMPARE_VECTOR_MIN_SCORE=0.30`。

## 🚀 快速开始

### 1. 创建虚拟环境并安装依赖（首次）

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

### 2. 配置密钥

```powershell
Copy-Item .env.example .env
# 编辑 .env：填入 LLM_API_KEY 与 EMBEDDING_API_KEY（SiliconFlow）
```

### 3. 启动前后端（推荐）

```bash
make start
# 等价于：powershell -ExecutionPolicy Bypass -File .\scripts\start_all.ps1
```

- 后端 FastAPI：http://localhost:8000 （健康检查 `/api/health`，交互式文档 `/docs`）
- 前端 Streamlit：http://localhost:8501

### 4. 停止

```bash
make stop
# 等价于：powershell -ExecutionPolicy Bypass -File .\scripts\stop_all.ps1
```

也可分两个终端手动起：`make backend`（仅后端，前台）、`make frontend`（仅前端，前台）。

> 本仓库 `Makefile` 是一等入口，所有目标显式调用项目 venv 内解释器（`.venv/Scripts/python.exe`），不串系统 Python；`make help` 查看全部目标。

## 🧪 评估入口

```bash
# 默认数据集 eval/datasets/eval_qa.jsonl，内部调用 scripts/run_eval.py
make eval

# 用 EVAL_DATASET 覆盖为其他评测集路径

# 仅检索指标（不生成答案）
make eval-fast
```

评估分组、gold 映射、阈值扫描等其余 `make` 目标以 `Makefile` 实际内容为准（`make eval-gold` / `make eval-threshold` / `make eval-test` 等）。本仓库不通过文档编造任何指标数字，结果见 `eval/results/` 下的真实运行记录。

## 📂 目录结构

```
SmartKB/
├── app/                    # 后端 FastAPI 应用
│   ├── api/                # 路由层：chat / compare / conversations / documents / health / knowledge / summaries
│   ├── core/               # RAG 核心引擎
│   │   ├── document_loader.py   # 多格式文档结构化解析 (PDF/DOCX/MD/TXT/HTML)
│   │   ├── sectionizer.py      # 章节树 + 章节内滑动窗口切片
│   │   ├── chunker.py           # 纯文本回退递归切片
│   │   ├── embedder.py          # 嵌入器 (SiliconFlow 云端, OpenAI 兼容)
│   │   ├── vector_store.py      # ChromaDB 向量存储
│   │   ├── retriever.py         # 旧检索器（关键词重排基线 / 降级）
│   │   ├── langchain_retriever.py # 召回 → 语义重排 → 证据门槛适配层
│   │   ├── reranker.py          # 语义重排器与关键词降级
│   │   ├── cross_doc.py         # 跨文档独立检索通道（阶段4.1 A2）
│   │   ├── refusal.py           # 拒答判定单一来源（gate / answer / none）
│   │   ├── answer_verifier.py   # 答案校验：引用合法性 / 支撑度 / 数字核对
│   │   ├── llm_client.py        # OpenAI 协议 LLM 客户端
│   │   ├── prompt_manager.py     # Prompt 模板管理
│   │   └── rag_engine.py         # 主编排
│   ├── models/             # Pydantic 数据模型
│   ├── services/           # 单例、历史、总结、对比等服务
│   ├── utils/              # 日志等工具
│   ├── config.py           # 全局配置 (Pydantic Settings)
│   └── main.py             # FastAPI 入口
│
├── frontend/               # Streamlit 前端
│   ├── streamlit_app.py    # 主入口
│   └── pages/              # 功能页面（见下）
│
├── prompts/                # Prompt 模板（rag_qa / summarize / no_context 等）
├── tests/                  # pytest 测试
├── eval/                   # 评估中心（数据集、指标、运行结果）
├── scripts/                # 命令行工具 + 起停脚本
├── data/                   # 运行时数据（uploads / chroma_db / app/smartkb.db）
├── docs/                   # 项目文档（architecture.md / api.md / deployment.md）
├── Makefile
├── requirements.txt
├── requirements-dev.txt
└── .env.example
```

## 🖥️ 前端页面入口

| 页面 | 文件 | 说明 |
|------|------|------|
| 知识库管理 | `frontend/pages/1_📚_知识库管理.py` | 上传文档、查看 collection 与文档索引 |
| 智能问答 | `frontend/pages/2_💬_智能问答.py` | 单文档 / 跨文档流式问答，查看 citations、retrieval 指标与 verification 校验结果 |
| 系统配置 | `frontend/pages/3_⚙️_系统配置.py` | 查看健康状态与模型、重排、门槛等参数 |
| **章节总结**（阶段3） | `frontend/pages/4_📄_章节总结.py` | 章级 / 全文 map-reduce 总结，SSE 推送 `chapter_started` / `chapter_done`，命中 `cache_hit` |
| **跨文档对比**（阶段3） | `frontend/pages/5_🔀_跨文档对比.py` | 多文档按维度对比矩阵，对应 `/api/compare` 接口族 |
| **历史与导出**（阶段3） | `frontend/pages/6_🗂️_历史与导出.py` | 会话列表、重命名（PATCH）、置顶、删除与 md / docx / json 导出，对应 `/api/conversations` 接口族 |

## 📡 API 速览

完整字段、请求 / 响应示例与 SSE 事件序列见 [docs/api.md](docs/api.md)；交互式文档：http://localhost:8000/docs

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查（嵌入 / 重排模型、维度、门槛口径） |
| POST | `/api/chat` | 同步问答（响应顶层含 `refused_by`、`verification`、`retrieval`、`citations`） |
| POST | `/api/chat/stream` | 流式问答（SSE）：conversation → citations → retrieval → delta×N → verification → done |
| POST | `/api/compare` | 发起多文档对比 |
| GET | `/api/compare` | 最近对比列表（摘要字段） |
| GET | `/api/compare/{id}` | 历史对比详情 |
| POST | `/api/documents/upload` | 上传文档（多文件，multipart） |
| POST | `/api/documents/ingest-text` | 导入纯文本 |
| GET | `/api/documents/list` | 已上传文件列表 |
| GET | `/api/knowledge/collections` | 所有知识库及片段数 |
| DELETE | `/api/knowledge/collections/{name}` | 删除整个知识库 |
| DELETE | `/api/knowledge/collections/{name}/source` | 按来源删除片段 |
| POST | `/api/documents/{doc_id}/summaries` | 生成章级 / 全文总结（命中缓存 `cached=true`） |
| POST | `/api/documents/{doc_id}/summaries/stream` | 流式总结（SSE：started → chapter_started×N → chapter_done×N → done；缓存命中 started → cache_hit → done） |
| GET | `/api/documents/{doc_id}/summaries` | 读取已缓存总结列表 |
| POST | `/api/conversations` | 新建会话 |
| GET | `/api/conversations` | 会话列表（`query` / `page` / `page_size` / `collection` 过滤） |
| PATCH | `/api/conversations/{id}` | 重命名会话 / 置顶（阶段5 新增，已落地） |
| GET | `/api/conversations/{id}` | 会话详情（含消息） |
| DELETE | `/api/conversations/{id}` | 删除会话（连带消息） |
| GET | `/api/conversations/{id}/export` | 导出会话（`format=md\|docx\|json`） |

## ⚙️ 关键配置（节选，完整见 `.env.example` 与 `app/config.py`）

| 环境变量 | 默认值 | 说明 |
|----------|--------|------|
| `LLM_API_KEY` | - | LLM 密钥（必填） |
| `LLM_BASE_URL` | `https://api.deepseek.com/v1` | LLM API 地址（兼容 OpenAI） |
| `LLM_MODEL` | `deepseek-chat` | 模型名 |
| `EMBEDDING_API_KEY` | - | SiliconFlow 嵌入密钥（必填，不进日志 / 界面 / 导出） |
| `EMBEDDING_MODEL` | `Pro/BAAI/bge-m3` | 嵌入模型 |
| `EMBEDDING_DIMENSION` | `1024` | 嵌入向量维度 |
| `RERANK_ENABLED` | `true` | 是否启用语义重排 |
| `RERANK_MODEL` | `Qwen/Qwen3-Reranker-8B` | 重排模型名 |
| `RETRIEVAL_TOP_K` | `20` | 向量召回候选数（重排前） |
| `RERANK_TOP_K` | `6` | 重排后保留条数 |
| `EVIDENCE_MIN_SCORE` | `0.35` | 单文档证据门槛（重排分，冻结值） |
| `COMPARE_VECTOR_MIN_SCORE` | `0.30` | 跨文档通道向量相似度门槛 |
| `CROSS_DOC_CHANNEL_ENABLED` | `true` | 跨文档独立通道开关 |
| `CROSS_DOC_PER_DOC_K` | `3` | 跨文档通道每篇保留证据数 |
| `CROSS_DOC_CANDIDATES_PER_DOC` | `10` | 跨文档通道每篇召回候选数 |
| `DEFAULT_COLLECTION` | `thesis_bge_m3` | 默认知识库 collection |

## 🔧 技术选型

| 组件 | 选型 | 说明 |
|------|------|------|
| Web 框架 | FastAPI 0.115 | 异步、Pydantic 类型校验、自动 OpenAPI |
| 前端 | Streamlit 1.39 | 单文件即可上线，适合内部工具与毕设演示 |
| 向量库 | ChromaDB 0.5 | 轻量嵌入式，文件持久化 |
| 嵌入 | SiliconFlow 云端 OpenAI 兼容接口 | `Pro/BAAI/bge-m3`，1024 维，免本地权重与 GPU |
| 重排 | SiliconFlow `/v1/rerank` | `Qwen/Qwen3-Reranker-8B`，失败降级关键词重排 |
| 编排 | LangChain LCEL | 链 + 自实现 Retriever 适配层；关闭则回退旧链路 |
| 持久化 | SQLite | 会话历史、章节总结缓存、对比记录（`./data/app/smartkb.db`） |
| 流式 | sse-starlette | 与 FastAPI 集成的 SSE |
| 测试 | pytest + httpx + TestClient | 单元 + 集成 |
| 配置 | Pydantic Settings | 类型安全的环境变量 |

## 📜 License

MIT © 2026 Li

---

> 💡 这是一个面向 AI 应用工程师岗位的毕设作品集项目，展示从需求到落地的完整 RAG 工程能力。欢迎 Issue & PR，也欢迎用作你自己学习 RAG 的起点。
