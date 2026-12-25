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
| `scripts/` | `start-dev.ps1` / `stop-dev.ps1` 开发环境编排 |

## 环境

| 项 | 版本 | 说明 |
|---|---|---|
| Python | **3.10.x**（实测 3.10.20） | `numpy==1.26.4` / `chromadb==0.5.5` 的 wheel 上限；不要用 3.13 新建 venv |
| Node / pnpm | 22.x / 11.x | 前端构建与开发 |
| 端口 | 后端 8000，前端 5173 | 被占用时脚本会直接报错，不静默改端口 |

## 快速开始

### 1. 后端

```powershell
cd backend

# 方式 A：复用已装好依赖的环境（本机旧项目 venv，最省事）
& "F:\project\smartkb-rag\.venv\Scripts\python.exe" -m uvicorn app.main:app --port 8000

# 方式 B：新建 3.10 环境
conda create -n wensu python=3.10 -y
conda activate wensu
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

- 健康检查：<http://127.0.0.1:8000/api/health>，接口文档：<http://127.0.0.1:8000/docs>
- 配置：复制 `.env.example` 为 `.env` 并填 `LLM_API_KEY` / `EMBEDDING_API_KEY`（`.env` 已被 gitignore）
- 测试：`python -m pytest -q`

### 2. 前端

```powershell
cd frontend
pnpm install
Copy-Item .env.example .env.local   # 默认 VITE_API_MODE=mock
pnpm dev                            # http://127.0.0.1:5173
```

- `mock`：不依赖后端与 API Key，6 屏用与设计图一致的假数据渲染，适合改样式、截图比对
- `real`：把 `.env.local` 改成 `VITE_API_MODE=real`，`/api` 由 Vite 代理到 8000

### 3. 一键启动

```powershell
# 后端用哪个解释器：优先 backend\.venv，其次 -Python 指定（本机可直接用旧项目 venv）
pwsh -File scripts\start-dev.ps1 -Python "F:\project\smartkb-rag\.venv\Scripts\python.exe"
pwsh -File scripts\stop-dev.ps1
```

日志写在 `.run\backend.log` / `.run\frontend.log`，PID 写在 `.run\pids.json`；端口被占用会直接报错而不是静默换端口。

### 4. 答辩演示（单端口，已可用）

```powershell
cd frontend; pnpm build
cd ..\backend
uvicorn app.main:app --port 8000     # 8000 直接就是前端：/ 返回 SPA，/api/** 是接口
```

> `backend/app/api/static_frontend.py` 会在 `../frontend/dist/index.html` 存在时自动接管静态资源与前端深链（`/library`、`/chat/demo` 回落 index.html），`/api/**` 拼错仍返回 JSON 404；`dist` 不存在则自动跳过，开发期照旧走 Vite 5173，两条链路互不影响。
>
> **打包必须带 real 模式**：`$env:VITE_API_MODE="real"; pnpm build`。不显式指定时产物默认走 mock 数据（界面上会看到"3,204 向量片段 / 5 篇已解析"这类假数字）。

### 5. 真实语料与评估

- 语料：12 篇中北大学学位论文 PDF 放在 `backend\data\corpus\theses\`（已 gitignore，著作权见「许可」）。导入：

```powershell
cd backend
& "F:\project\smartkb-rag\.venv\Scripts\python.exe" scripts\import_theses.py   # 幂等，可重跑
```

- 12 篇**全部入库可检索**，其中 **4 篇是纯图扫描件**，走「云端 PaddleOCR-VL 离线一次性转 Markdown → 本地解析」的分支：
  - OCR 产物已在 `backend\data\ocr\<doc_id>\page_XXXX.md`（1-based 物理页，已 gitignore），**在线服务只读本地文件，断网也能跑**；
  - 重新生成 OCR（需要 `PADDLEOCR_TOKEN`，写在 `.env`，不要提交）：

```powershell
cd backend
& "F:\project\smartkb-rag\.venv\Scripts\python.exe" scripts\ocr_theses.py --resume
& "F:\project\smartkb-rag\.venv\Scripts\python.exe" scripts\verify_ocr_pages.py          # 抽 10 页位图核对页码
& "F:\project\smartkb-rag\.venv\Scripts\python.exe" scripts\verify_ocr_chunk_pages.py   # 全量 chunk 页内命中校验
```

  - 两个解析分支的块数/硬切率对照：`scripts\ocr_branch_stats.py`。
- 评估：`make eval-real`（104 题真实评测集，见 `backend\eval\datasets\`），报告在 `docs\评测集与阈值标定报告.md`。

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
- **前端端口冲突**：`scripts/start-dev.ps1 -FrontendPort 5174`，代理目标不变。
- **CJK 字体发虚**：设计用 Noto Serif SC / Noto Sans SC；未安装时回退到 Songti SC / SimSun（Windows 自带），标题观感会略细。

## 许可

见 `backend/LICENSE`。本地语料为中北大学学位论文 PDF（`backend/data/corpus/theses/`，已 gitignore），著作权归原作者与培养单位，仅用于本毕业设计本地解析与评测，不随仓库分发。