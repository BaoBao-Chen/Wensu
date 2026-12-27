# 系统架构与目录地图（agent-docs/architecture.md）

## 1. 一句话定位
文溯 WenSu 是面向毕业设计论文场景的 RAG 文献问答与跨文档对比系统：上传 PDF/Word 论文，按章节解析（扫描件离线走 PaddleOCR-VL 预处理），做向量检索 + 语义重排 + 证据门槛拒答，答案逐句标注原文出处；支持章节自动总结、跨文档对比（当前产品定义：**只输出对比结论**）、会话历史管理与导出。

## 2. 技术栈
- **后端**：Python（uv 托管 3.11，`requires-python = ">=3.10,<3.12"`）+ FastAPI + Uvicorn + SQLite（业务持久化）+ ChromaDB（向量持久化）+ LangChain LCEL（编排，`LANGCHAIN_ENABLED` 控制，false 回退检索直连链路）+ httpx/OpenAI 兼容客户端。
- **前端**：React 18 + TypeScript + Vite 6 + Tailwind CSS 3 + Radix UI + TanStack Query + Zustand + React Router 6 + `react-markdown`（`remark-gfm`）。
- **外部模型服务**（OpenAI 兼容协议，走 `.env` 配置）：
  - 主 LLM：DeepSeek（本地 `.env` 为 `LLM_MODEL=deepseek-flash`，`LLM_BASE_URL=https://api.deepseek.com`），OpenAI 兼容端点通用（也可切千问等）。
  - 嵌入 Embedding：SiliconFlow `Pro/BAAI/bge-m3`（1024 维），`/v1/embeddings`。
  - 重排 Rerank：SiliconFlow `Qwen/Qwen3-Reranker-8B`（`/v1/rerank`），超时/401 等失败会降级为向量/关键词序，接口不直接 500，响应里带降级标记（如 `rerank_degraded`）。
  - 离线 OCR：百度 AI Studio PaddleOCR Job API（`PADDLEOCR_MODEL=PaddleOCR-VL-1.8`），**仅用于离线论文数据准备，在线问答/检索链路不依赖它**。
  - 离线评测副评：千问系模型（如 `qwen4-max`）通过 `JUDGE_*` 配置，属于离线双评实验链路，不影响日常启动。

## 3. 进程与端口拓扑
- **后端**：`http://127.0.0.1:8000`，FastAPI 应用入口 `backend/app/main.py` 中的 `app.main:app`。
  - 健康检查：`GET http://127.0.0.1:8000/api/health`（返回 200）。
  - Swagger：`http://127.0.0.1:8000/docs`（注意这是 API 路由前缀路径，不是仓库里的文档目录）。
  - **单实例约束**：正式试用不要加 `--reload`，不要同时起多个 uvicorn 抢 8000（Windows 上多实例或 reload 父子进程容易导致 PID 与监听者错位）。
- **前端**：Vite dev server，`http://127.0.0.1:5173`，`--strictPort`。
  - 环境变量（`frontend/.env.local` 或 `Makefile` 导出）：`VITE_API_MODE=real`、`VITE_API_BASE=/api`、`VITE_PROXY_TARGET=http://127.0.0.1:8000`（Vite 将 `/api` 代理到 8000）。
  - `VITE_API_MODE=mock` 只用于早期静态原型预览，正式验收禁用 mock。
- **一键启停**：根目录 `make start` / `make stop` → `uv run --no-project python scripts/dev.py start|stop`（用 `--no-project` 是避免在根目录触发无 `pyproject.toml` 的 uv 项目报错，纯标准库 Python 脚本跨平台运行）。

## 4. 仓库目录地图（迁移后最新版）
```
Wensu/
├── AGENT.md                 # Agent 强制入口与红线（已入 Git）
├── agent-docs/              # Agent 专题文档（已入 Git）
│   └── docs/                # 原根目录 docs/ 整体迁入：接口契约 v1、设计原型、决策与历史评测档案
│       ├── design/index.html  # UI 视觉基准原型（改 UI 前先对照）
│       └── 00_前后端接口契约_v1.md # 前后端接口契约基线
├── backend/                 # FastAPI 后端
│   ├── pyproject.toml / uv.lock # 依赖唯一来源（uv 管理）
│   ├── requirements*.txt        # uv export 自动生成（禁手改）
│   ├── .env / .env.example      # 密钥与模型配置（.env 永不入库）
│   ├── app/
│   │   ├── main.py          # FastAPI 装配入口
│   │   ├── api/             # 路由层（会话问答 SSE、文档库、章节、对比、历史等）
│   │   ├── core/            # 检索、重排、生成等核心引擎
│   │   ├── services/        # 业务服务：对比 compare_service、OCR 任务 ocr_jobs、可比性缓存等
│   │   ├── config.py        # pydantic settings 读取 .env，并自动 mkdir 数据目录
│   │   ├── db.py            # SQLite 连接与建表/迁移，自动创建 DB 父目录
│   │   └── models/ utils/ prompts(上级目录)
│   ├── prompts/             # 提示词模板
│   ├── scripts/             # 导入、OCR、评测脚本（python -m ... 用 uv run 调用）
│   ├── eval/                # 离线评测 runner、双评 judge_clients、数据集（results 为本地运行产物不入库）
│   ├── tests/               # pytest（离线 mock 为主，基线 670 项通过）
│   └── data/                # 【永不入库】本地数据（详见 data-and-keys.md）
├── frontend/                # React 前端（无子目录 README，说明见 AGENT.md / dev-workflow.md）
│   ├── package.json         # 含 packageManager: pnpm@11.22.0
│   ├── pnpm-lock.yaml       # 前端唯一锁文件
│   ├── scripts/assert-real.mjs # 构建门禁：阻止 mock 模式打包
│   └── src/                 # pages（ChatPage / ComparePage / 文档库等）+ components + api + lib
├── scripts/dev.py           # 跨平台后台启停脚本（归属校验 + 进程树终止 + 端口反查兜底）
├── Makefile                 # 根标准工作流（Windows cmd.exe 与 POSIX 双兼容）
└── README.md                # 仅给人看：真人办 Key、装工具、最简启动（由用户亲自维护）
```

## 5. 核心数据流与持久化
1. **文档入库**：PDF/Word 解析/离线 OCR → 按章节切分（`CHUNK_SIZE` / `CHUNK_OVERLAP`）→ 调 SiliconFlow `bge-m3` 批量嵌入 → 写入 Chroma（`VECTOR_DB_PATH=./data/chroma_db`，collection 以 `.env` 的 `DEFAULT_COLLECTION` 为准）→ 元数据/文档注册表写 SQLite。
2. **问答 SSE**：问题 → 向量召回 `RETRIEVAL_TOP_K`（如 20）→ 重排取 `RERANK_TOP_K`（如 6）→ 硬证据门槛 `EVIDENCE_MIN_SCORE`（默认 0.30）过滤，全低于门槛走拒答话术（不送 LLM 编造）→ 命中则组装上下文调 LLM → SSE 推送步骤事件（`steps`）、增量答案、引用角标与证据片段。前端用 EventSource/fetch 流解析并渲染 Markdown 与角标溯源。
3. **SQLite（`APP_DB_PATH=./data/app/smartkb.db`）**：集中保存 `documents`（文档注册表）、会话与消息（`conversations` 等）、章节总结缓存（内容哈希复用）、跨文档对比记录（`comparisons` 表）等。删库 = 用户历史记录全丢。
4. **跨文档对比（当前最新契约）**：
   - 后端 `compare_service.py` 只生成一份 **Markdown 对比结论**（单次 LLM 调用，失败/裸 JSON 有清洗与一次重试、要点兜底），响应中旧的结构化展示字段置空：`matrix=[]`、`differences=[]`、`difference_cards=[]`、`alignment=None`。
   - 前端 `ComparePage.tsx` 只渲染结论卡（`MarkdownAnswer`）与「复制结论」「插入第二章」操作，角标点击用 `window.open(fileUrl(ev))` 打开对应 PDF 原页；历史回读同样只显示结论；导出时 `buildPayload` 传 `comparison: null` 保证导出也只有结论。
