# AGENT.md — 文溯 WenSu 智能体接管总纲

> 本文件是给 AI Agent 读的**强制入口文档**（本仓库已进 Git，供任何接管项目的 Agent 阅读）。
> 根目录 `README.md` 只写给人看的内容（真人要办的 API Key、装工具、最简启动），不要往里堆代码实现细节。
> 专题细节统一放在根目录 `agent-docs/` 下；历史接口契约、设计原型与评测档案已从原 `docs/` 迁入 `agent-docs/docs/`。

---

## 0. 毕设课题任务书专项 SOP（用户围绕课题提需求时先读这里）

本项目对应毕设课题：**《基于RAG的毕设文档智能问答系统的设计与实现》**。凡是用户围绕课题功能讲解、答辩介绍或实验指标提需求，**先去查 `agent-docs/thesis-taskbook-sop.md`**（已完整内嵌课题要求，跨机器可用）：

| 用户的典型说法 | 你要做什么 | 去看哪一节 |
|---|---|---|
| 「给我系统效果评估」「准确率和召回率给我一下」「帮我出评估报告/论文实验小节」 | 优先读本地现成的有效评测产物秒级交付（双评审准确率 + 检索召回率），标明来源/日期/口径；用户要同一轮完整报告再按 SOP 冒烟+全量重跑 | `agent-docs/thesis-taskbook-sop.md` **第 3 节** |
| 「讲讲 XX 功能怎么回事」「上传/溯源/总结/对比/防幻觉是怎么实现的」「答辩怎么介绍这个技术栈」 | 按任务书 vs 真实代码对照表与代码坐标讲解，**如实说明 Streamlit 已演进为 React + FastAPI、默认切分为章节树打包 `section_tree_v2`** | `agent-docs/thesis-taskbook-sop.md` **第 2 节** |
| 「批量跑论文 OCR」「新机器上跑评估缺论文语料」「语料要不要推仓库」 | 本地语料 `backend/data/corpus/theses/` 永不入库；PaddleOCR-VL-1.8 免费 API 每日上限 20,000 页够用；缺本地 PDF/向量库时如实告知用户提供语料，严禁编数 | `agent-docs/thesis-taskbook-sop.md` **第 4 节** |

> 评估数字防坑速记：**严禁引用旧的 `backend/eval/results/real_eval/` 失真报告**（索引重建后旧 chunk_id gold 失配导致 Recall@6 仅 0.11）；**很多叫 `*_full` 的目录其实是 `retrieval` 模式跑的，`baseline.answer_side` 为空**；正式重跑必须显式传配套 `remapped` gold 与全新 `--out` 目录，并先跑 `--limit 5` 冒烟。

---

## 一、工程红线（最高优先级，违反即视为糊弄交付）

### 1. 后端依赖只允许用 uv，严禁 pip 绕路
- **严禁执行**：`pip install ...`、`python -m pip install ...`、`pip3 install ...`，以及绕过声明直接往虚拟环境里塞包的 `uv pip install ...`。
  后果：包装进了 `.venv` 却没进 `pyproject.toml` / `uv.lock`，别人拉仓库一同步就缺包，属于典型“在我电脑上能跑”的糊弄行为。
- **唯一标准做法**（在 `backend/` 目录下执行）：
  - 加运行时依赖：`uv add 包名` 或 `uv add "包名==版本"`（自动更新 `pyproject.toml` 与 `uv.lock` 并同步 `.venv`）
  - 加测试/开发依赖：`uv add --dev 包名`
  - 移除依赖：`uv remove 包名`
  - 按锁文件同步环境：`uv sync`（禁止用 `pip` 代替）
  - 运行 Python / pytest / uvicorn 脚本：一律用 `uv run ...`（例如 `cd backend && uv run pytest tests -q`），不要依赖激活虚拟环境后裸跑 `python` 碰运气。
- **Python 解释器不用人装也不用 pip 装**：`backend/pyproject.toml` 中 `requires-python = ">=3.10,<3.12"`，交给 uv 自动下载并托管 Python 3.11（不要试图降级改区间去适配系统 Python 3.13——锁定的 `numpy==1.26.4`、`chromadb` 等老包在 3.13 下没有预编译 wheel）。

### 2. requirements.txt 严禁手改，只能 uv 导出
- **严禁手动编辑** `backend/requirements.txt`、`backend/requirements-dev.txt`（包括加包、改版本号、加注释）。
- **唯一生成方式**：在仓库根目录执行 `make export-requirements`（等价于两条 `uv export --format requirements-txt ...`，完整参数见 `agent-docs/dev-workflow.md`）。
- 依赖的唯一事实来源是 `pyproject.toml` + `uv.lock`，`requirements*.txt` 只是对外兼容导出物。

### 3. 前端包管理只允许 Corepack pnpm
- **严禁**：任何 `npm install` / `npm ci` / `yarn` 命令，严禁用 npm 全局安装 pnpm 或任何包（`-g` / `--global`），严禁提交 `package-lock.json` 或 `yarn.lock`。
- **唯一标准做法**：使用 Node.js 自带的 Corepack 按 `frontend/package.json` 的 `"packageManager": "pnpm@11.22.0"` 精确运行：
  - 装依赖：`cd frontend && corepack pnpm install --frozen-lockfile`（或直接根目录 `make setup`）
  - 增删依赖：`cd frontend && corepack pnpm add 包名` / `corepack pnpm remove 包名`（必须同步提交更新后的 `frontend/pnpm-lock.yaml`）
  - 跑脚本：`corepack pnpm test` / `corepack pnpm typecheck` / `corepack pnpm build`（或直接 `make test-frontend` / `make typecheck` / `make build`）

### 4. Make 是标准工作流入口，不另起炉灶
- 根目录 `Makefile` 已封装 `setup`、`init-env`、`start`、`stop`、`test`、`test-backend`、`test-frontend`、`typecheck`、`lint`、`build`、`export-requirements`、`doctor`、`clean`。
- 能用 `make <target>` 的统一走 Makefile；修改 Makefile 必须兼容 **Windows GNU Make（默认 shell 是 `cmd.exe`，没有 `bash`/`sh` 语法）** 和 Linux/macOS 双平台。

### 5. 严禁假实现、假数据、假测试糊弄验收
- **严禁注释/删除失败测试、放宽断言、滥用 `@ts-ignore` 或跳过类型检查来让测试“变绿”**。测试挂了先修代码根因。
- **严禁只跑一部分测试就说“全量通过”**：汇报测试结果时必须贴真实命令与真实通过数（如后端 `pytest tests -q` 全量、前端 `vitest run` 全量）。
- **严禁 mock 数据冒充真实联调结果**：前端联调与验收必须 `VITE_API_MODE=real`（`make build` 已内置 `assert-real.mjs` 强制门禁，mock 构建直接失败）。
- **严禁编造未实测的评测指标、耗时、准确率**。没跑就是没跑，如实说明。

### 6. 严禁动用户真实数据、密钥与无关改动
- **`backend/data/` 任何内容都不许删、不许清空、不许提交进 Git**（详见 `agent-docs/data-and-keys.md`）：
  - 论文原件、用户上传件、OCR 产物、Chroma 向量库、SQLite 库（`smartkb.db` 内存着真实会话、对比记录、章节摘要、文档注册表）一律保护。
  - 测试产生的临时会话/对比记录：必须带唯一测试标记自造、测完按标记精确删除，**严禁 `DELETE` 全表或删库重建**。
- **密钥安全**：`backend/.env` 永不入库、永不写进文档/回复/日志明文。嵌入服务必须用 `pk-` 开头新 Key（SiliconFlow 的 `sk-` Key 于 2027-01-01 废弃）。
- **对比页当前产品契约 = 只输出「对比结论」**：用户已明确砍掉维度对齐表、方法差异卡、对齐度等模块，**严禁自作主张加回来**（详见 `agent-docs/pitfalls-and-lessons.md`）。
- **Git 洁癖纪律**：
  - 只允许显式 `git add <具体文件路径>`；**严禁 `git add .` / `git add -A`**。
  - 工作区里存在外部工具或用户自己改的脏文件（如 `userIdentity*`、`LICENSE`、根 `README.md`、用户手动删掉的几个子目录 README），**不是你改的不要碰、不要提交、不要回退**，也不要替用户提交这些未要求提交的改动。
  - 严禁 `git reset --hard`、`git checkout -- .`、`git clean -fd` 等破坏性命令；未经用户明确要求，绝不 `git push`、不强推改写远程历史。

---

## 二、常用命令速查（在仓库根目录 `F:\project\Wensu` 执行）

```bash
make doctor             # 检查 make / uv / corepack / pnpm / node / python 工具链
make setup              # 后端 uv sync + 前端 corepack pnpm install --frozen-lockfile
make init-env           # 首次从 .env.example 生成 .env / .env.local（不覆盖已有文件）
make start              # 后台拉起 FastAPI(8000) + Vite(5173)，写 PID 到 .run/pids.json
make stop               # 按归属校验停掉进程树并确认 8000/5173 端口释放（失败返回非零）
make test               # 后端 pytest 全量 + 前端 vitest 全量
make typecheck          # 前端 tsc --noEmit
make build              # 前端强制 real 模式构建（含 tsc + assert-real 门禁）
make export-requirements  # 用 uv export 重新生成两份 requirements（绝不手改）
```

前端常用脚本（在 `frontend/` 下）：`corepack pnpm dev` / `corepack pnpm test` / `corepack pnpm typecheck` / `corepack pnpm lint` / `corepack pnpm build`。前端没有保留 README，说明都在这里和 `agent-docs/dev-workflow.md`。

---

## 三、专题文档索引（`agent-docs/`）

| 文件 | 什么时候读 |
|---|---|
| `agent-docs/thesis-taskbook-sop.md` | **用户提课题功能讲解、答辩介绍、系统效果评估/准确率与召回率、论文实验指标定义、批量 OCR 或语料缺失时（毕设课题专项交付手册）** |
| `agent-docs/architecture.md` | 改后端管线、数据库表、检索/问答/对比流程、前端页面路由前 |
| `agent-docs/dev-workflow.md` | 配环境、改 Makefile / 启停脚本、装依赖、写前后端脚本前（含错误 vs 标准姿势对照表） |
| `agent-docs/data-and-keys.md` | 涉及 `backend/data/` 文件清理、日志位置、`.env` 变量、4 个第三方平台 API Key 申请与排错时 |
| `agent-docs/testing-and-safety.md` | 写测试、跑回归、清理测试数据、执行 git commit 前 |
| `agent-docs/pitfalls-and-lessons.md` | 遇到诡异的 Windows 进程/编码/Key 失效/前端交互问题，或准备改对比页/展示形式前（先避坑） |
| `agent-docs/docs/` | 从原根目录 `docs/` 整体迁移来的档案：`00_前后端接口契约_v1.md`（接口契约基线）、`design/index.html`（UI 视觉基准原型，改 UI 前先看）与 `设计说明.md`、`decisions/`（技术选型决策）、后端迁移与历史评测报告 |
