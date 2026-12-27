# 文溯 WenSu

基于 RAG 的毕设文档智能问答系统 —— FastAPI 服务层 + React 高保真前端。

批量上传 PDF / Word 毕设文档，用自然语言提问，答案逐句标注原文出处（页码 / 章节 / 段落），支持章节自动总结、跨文档对比、问答历史管理与导出。检索不到依据时直接拒答，不编造。

```
frontend (React 18 + TS + Vite)  ── /api/* ──▶  backend (FastAPI + LangChain LCEL)
        ↑ 代码在 frontend/                          ├─ pdfplumber / python-docx 解析
        │                                           ├─ 章节识别 + 滑动窗口切分（500/50）
   设计图优先，一切以                          ├─ BGE-M3(1024) 向量 + Chroma
   docs/design/index.html 为准                  ├─ Qwen3-Reranker-8B 重排（失败降级）
                                                ├─ DeepSeek 流式生成 + 引用校验 + 拒答
                                                └─ SQLite：会话 / 摘要 / 对比 / 文档注册表
```

## 目录

| 路径 | 内容 |
|---|---|
| `backend/` | FastAPI 服务、RAG 管线、SQLite、pytest 回归、eval 评测脚本 |
| `frontend/` | React 应用（6 屏），`VITE_API_MODE=mock` 可脱离后端跑 |
| `docs/` | 接口契约、迁移记录、前端骨架说明、设计原型副本 |
| `docs/design/` | 设计原型 `index.html` 与 `设计说明.md`（**视觉基准，改 UI 前先看它**） |
| `scripts/` | `dev.py` 跨平台启停脚本（由 `make start` / `make stop` 通过 uv 调用，纯标准库） |

## 环境（最小准备，不过度装工具）

**只需要 3 个工具：Git、uv、Node.js（含 pnpm）。Python 不用自己装！**

| 工具 | 需要手动装吗 | 说明 |
|---|---|---|
| Git | 手动装（或用 GitHub 下载 ZIP） | 拉取代码 |
| **uv** | **手动装** | **Python 和依赖都归它管**：`uv` 按 `backend/pyproject.toml` 的 `requires-python` **自动下载/选择托管的 Python 3.10/3.11**（装在 `uv` 自己的目录里），自动建 `backend/.venv`、自动 `uv sync` 装依赖。不需要手动下载 Python，也不需要 Conda |
| **Node.js LTS**（含 pnpm） | **手动装 Node.js** | 前端开发/构建。安装 Node 后在终端跑一次 `corepack enable` 即可获得 pnpm（uv 不管前端 Node，所以这一项躲不开） |
| GNU Make | 可选 | 装了有 `make start / test / build` 快捷入口；**不装 make 也完全能用**，直接跑对应的 `uv` / `pnpm` 命令即可 |

> 后端与前端都不需要安装 MySQL / Redis / Docker / Tesseract / LibreOffice：数据库用内嵌 SQLite + ChromaDB，PDF 解析用纯 Python `pdfplumber`。云端 OCR 仅在手动重跑离线扫描件导入脚本时才需要 `PADDLEOCR_TOKEN`。
> 唯一外部门槛是两个 API Key（LLM Key 和 SiliconFlow 向量 Key，填进 `backend/.env`），见下文。

## 快速开始（推荐：Makefile + uv）

### 0. 首次准备

```bash
# 1) 安装前后端全部依赖（uv 自动下载/选择 Python 并 uv sync；前端按 lockfile 安装）
make setup

# 2) 首次生成配置文件（已存在的 .env / .env.local 不会被覆盖）
make init-env

# 3) 编辑 backend/.env 填入密钥：
#    LLM_API_KEY（DeepSeek 等 OpenAI 兼容 LLM）、LLM_BASE_URL、LLM_MODEL
#    EMBEDDING_API_KEY（SiliconFlow 向量 Key，建议 pk- 开头新 Key）与 EMBEDDING_BASE_URL / EMBEDDING_MODEL
#    RERANK 复用 EMBEDDING_API_KEY，也可单独配 RERANK_API_KEY
#    前端 .env.local 已默认 VITE_API_MODE=real、VITE_PROXY_TARGET=http://127.0.0.1:8000

# 工具链自检
make doctor
```

### 1. 启动开发环境

前台方式（两个终端分别运行，跨平台、无 `--reload` 多实例问题）：

```bash
make backend      # 后端 http://127.0.0.1:8000（或 make -C backend backend）
make frontend     # 前端 http://127.0.0.1:5173
```

后台一键方式（Makefile 直接调 uv + Python 管理后台进程，不依赖 PowerShell；日志与 PID 在 `.run/`）：

```bash
make start
make stop
```

- 后台启停等价命令（不用 make 时）：`uv run --no-project python scripts/dev.py start` 与 `... stop`。
- 前台进程停止方式：直接在对应终端按 `Ctrl + C`。

### 2. 常用命令

```bash
make test            # 后端 pytest（uv run）+ 前端 vitest
make typecheck       # 前端 tsc --noEmit
make build           # 前端生产构建（强制 VITE_API_MODE=real + tsc + vite build）
make clean           # 清理 Python 缓存（不动数据库、上传文件和向量库）
```

- 后端健康检查：<http://127.0.0.1:8000/api/health>，Swagger：<http://127.0.0.1:8000/docs>
- 不用 make 时的等价命令：
  - 后端：`cd backend && uv sync && uv run uvicorn app.main:app --host 127.0.0.1 --port 8000`
  - 前端：`cd frontend && pnpm install --frozen-lockfile && pnpm dev --port 5173`
- 修改后端依赖：用 `cd backend && uv add 包名` / `uv remove 包名` 管理 `pyproject.toml`（自动更新 `uv.lock` 并安装）。
- **`requirements.txt` 绝不手改**：需要时统一执行 `make export-requirements`（内部用 `uv export` 从锁文件导出，生成 pip 可用的兼容文件）。`requirements-parse.txt` 是历史解析基准实验专用依赖，不属于默认运行环境。

## 手动与历史脚本说明（非首选）

### 1. 后端（不用 make 时）

```powershell
cd backend
uv sync
uv run uvicorn app.main:app --port 8000
uv run pytest -q
```

### 2. 前端（不用 make 时）

```powershell
cd frontend
pnpm install
# 首次复制 .env.example 为 .env.local（默认已是 VITE_API_MODE=real）
Copy-Item .env.example .env.local -ErrorAction SilentlyContinue
pnpm dev
```

- `mock`：不依赖后端与 API Key，用本地前端假数据渲染（仅供改样式截图；正式打包门禁拒绝 mock）。
- `real`：`VITE_API_MODE=real`，`/api` 由 Vite 代理到 8000（默认配置即 real）。

## 单端口部署（答辩演示）

```bash
make build
cd backend && uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

8000 端口直接托管前端 SPA 与 `/api/**` 接口。

> `backend/app/api/static_frontend.py` 会在 `../frontend/dist/index.html` 存在时自动接管静态资源与前端深链（`/library`、`/chat/demo` 回落 index.html），`/api/**` 拼错仍返回 JSON 404；`dist` 不存在则自动跳过，开发期照旧走 Vite 5173，两条链路互不影响。
>
> **打包必须带 real 模式**：`make build` 和 `pnpm build` 都已内置 `assert-real.mjs` 门禁，mock 模式下会直接报错退出，杜绝产物混入假数据。

## 真实语料与评估

- 语料：12 篇中北大学学位论文 PDF 放在 `backend\data\corpus\theses\`（已 gitignore，著作权见「许可」）。导入：

```powershell
cd backend
uv run python scripts/import_theses.py   # 幂等，可重跑
```

- 12 篇**全部入库可检索**，其中 **4 篇是纯图扫描件**，走「云端 PaddleOCR-VL 离线一次性转 Markdown → 本地解析」的分支：
  - OCR 产物已在 `backend\data\ocr\<doc_id>\page_XXXX.md`（1-based 物理页，已 gitignore），**在线服务只读本地文件，断网也能跑**；
  - 重新生成 OCR（需要 `PADDLEOCR_TOKEN`，写在 `.env`，不要提交）：

```powershell
cd backend
uv run python scripts/ocr_theses.py --resume
uv run python scripts/verify_ocr_pages.py
uv run python scripts/verify_ocr_chunk_pages.py   # 全量 chunk 页内命中校验
```

  - 两个解析分支的块数/硬切率对照：`scripts\ocr_branch_stats.py`。
- 评估：`make -C backend eval-real`（104 题真实评测集，见 `backend\eval\datasets\`），报告在 `docs\评测集与阈值标定报告.md`。

## 文档索引

| 文档 | 看什么 |
|---|---|
| `docs/00_前后端接口契约_v1.md` | 联调唯一依据：路径、字段、SSE 帧、缺口优先级 |
| `docs/decisions/01_前端技术选型.md` | 前端每一层选型与「为什么不选其他」 |
| `docs/decisions/02_后端技术选型.md` | 后端每一层复核、依赖风险、P0 缺口清单、**解析与切块实测** |
| `docs/decisions/03_前后端融合路线.md` | 阶段路线 P0–P5、门禁、风险登记与分诊、论文映射 |
| `docs/解析与切块实测报告.md` | 12 篇真实论文的扫描件判定、OCR 实测、目录页排除、章节树、切块统计 |
| `docs/评测集与阈值标定报告.md` | 104 题评测集、Recall/MRR/nDCG、阈值扫描与推荐值 |
| `docs/backend-migration.md` | 迁移清单、测试基线、P0 实现说明 |
| `docs/frontend-scaffold.md` | 前端骨架：已还原 / 未还原 / 已知偏差、真通与 mock 清单 |
| `docs/design/index.html` | 可交互原型（双击即开），6 屏 + 设计规范页 |

## 常见问题

- **嵌入维度 409**：换过嵌入模型但没重建索引。删掉对应 collection（`DELETE /api/knowledge/collections/{name}`）后重新导入；不要混用不同维度的向量。
- **SSE 没反应**：前端必须用 `fetch` + `ReadableStream` 读 `POST /api/chat/stream`，原生 `EventSource` 不支持带 body 的 POST。
- **前端端口冲突**：`make start FRONTEND_PORT=5174` 或 `cd frontend && pnpm dev --port 5174 --strictPort`（代理目标不变）。
- **CJK 字体发虚**：设计用 Noto Serif SC / Noto Sans SC；未安装时回退到 Songti SC / SimSun（Windows 自带），标题观感会略细。

## 许可

见 `backend/LICENSE`。本地语料为中北大学学位论文 PDF（`backend/data/corpus/theses/`，已 gitignore），著作权归原作者与培养单位，仅用于本毕业设计本地解析与评测，不随仓库分发。