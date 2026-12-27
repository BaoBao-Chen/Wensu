# 测试验收与安全纪律（agent-docs/testing-and-safety.md）

## 1. 标准测试与质量门禁命令

### 后端（在仓库根目录或 `backend/` 下）
```bash
# 推荐（根目录封装好的全量测试，后端 pytest + 前端 vitest 一起跑）
make test

# 单独跑后端（在 backend/ 目录下，走 uv 环境）
cd backend
uv run pytest tests -q          # 全量回归（基线：670 passed）
uv run pytest tests -q -x       # 定位问题时失败即停
```
- 后端测试设计为**离线 mock 友好**（LLM/嵌入/向量库在测试内 mock，不依赖真实外网 API 也能跑）。
- 部分集成路径若发起真实 Rerank 请求，401/超时按设计降级为向量序，不应导致测试 500；如果离线跑出现意外外网挂起，检查是不是有代码绕过了 mock 去读真实 `EMBEDDING_API_KEY`。
- 依赖变更后除了跑测试，还要确认 `backend/requirements*.txt` 是用 `make export-requirements` 重新生成的。

### 前端（根目录或 `frontend/` 下，走 Corepack pnpm）
```bash
make typecheck       # tsc --noEmit，必须 0 error
make test-frontend   # corepack pnpm test（vitest run），基线 201 passed（19 个文件左右，随测试增加而增长）
make lint            # eslint src --max-warnings 0
make build           # 强制 real 模式门禁 + tsc + vite build
```

## 2. 不许糊弄测试结果
- 汇报时必须写清楚：**跑了哪条命令、多少 passed / failed、是否全量**。不允许用“跑了一个 smoke 过了”冒充全量回归通过。
- 严禁把失败测试 skip 掉、注释掉、删除测试文件、或者把断言改成恒真（如 `expect(true).toBe(true)`）。契约真的变了（例如对比页只保留结论），应当**把旧契约断言同步改成新契约的精确断言**（如断言结论非空、`matrix === []`、`differences === []`、页面不渲染对齐表），而不是删测试了事。
- 修改共享组件/全局样式（如 `globals.css`、拖拽区、按钮基类）时，除了单页验证，必须跑前端 typecheck、vitest 和 build，并检查窄屏下不要出现文字逐字竖排、长表列宽被挤成几十像素的问题。

## 3. 真实数据保护（测试不许毁掉用户数据库）
用户的真实数据在 `backend/data/app/smartkb.db`（会话、对比历史、章节摘要）和 `backend/data/uploads/`、`backend/data/chroma_db/` 中。**不允许清空任何一张业务表或删库重建。**
- 做端到端浏览器验证时：
  - 新建会话/对比使用带**唯一测试标记**的问题文本（例如带时间戳的 `__test_probe_<timestamp>` 标识），方便精确识别。
  - 测完后通过 API 删除接口或按唯一标记 SQL 精确删除自造行（仅删自己刚造的那几行，带明确 `WHERE` 条件），不要把 `conversations` 或 `comparisons` 整表清空。
  - 重要操作前记录开工前各表行数，收工后核对行数已还原（保留用户原有的对比记录和文档数不变）。
- 上传测试文件若需要落盘，测完确认对应测试文档已注销/清理（不要误删原有的几十篇论文注册表记录和向量 collection）。

## 4. Git 提交与分支纪律
1. **只提交自己本次改动的文件**：
   - 提交前执行 `git status --short` 和 `git diff --cached --name-status` 核对。
   - 用显式路径 `git add file1 file2 ...`（新建多个文件逐个点名，不要图省事 `git add .` 或 `git add agent-docs/` 一把全加——子目录里可能有别人未提交的修改）。
   - 普通 `git commit -m "..."`（**不要加 `-a`**），`-a` 会把所有已跟踪文件的外部修改（包括你不该管的脏文件）全部卷进提交。
2. **当前仓库已知的“非本轮任务、不要动”的工作区改动类型**（只是示例原则，以 `git status` 实际为准）：
   - 用户自己正在写的根目录 `README.md`，以及用户自己手动删除的几个 README（`backend/README.md`、`backend/README.smartkb.md`、`frontend/README.md`）：不恢复、不暂存、不替用户提交（除非用户明确说“一起提交 README 改动”）。
   - 外部工具改过的文件（如 `backend/LICENSE`、`backend/app/__init__.py`、若干 `test_*.py`、`userIdentity*` 文件，以及移动到 `agent-docs/docs/design/index.html` 的那处本地修改）：不要回退、不要夹带提交。
   - 移动带未提交改动的文件/目录时，用 `git mv` 移动后用 `Get-FileHash` 校验工作区文件哈希不变，提交前确认该文件在暂存区只有纯 rename（旧 blob），本地修改仍留在 unstaged。
3. **禁止的操作**：`git reset --hard`、`git checkout -- <文件>` 覆盖未提交改动、`git clean -fd`、`git commit --amend` 改别人已推或不在本轮的提交（除非用户明确指定）。未收到明确 push 指令时只 commit 到本地 `main`，不 push。
4. **提交前最后三问**：
   - `git ls-files backend/data` 是否为空？（`backend/data` 任何文件都不许进版本库）
   - 有没有把 `.env`、真实 API Key、论文 PDF 或 OCR 原文大段内容提交进去？
   - 暂存区里有没有混入用户/外部进程留下的无关改动？
