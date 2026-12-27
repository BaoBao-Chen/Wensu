# 踩坑案例库与可复用经验（agent-docs/pitfalls-and-lessons.md）

> 以下全部是本项目开发过程中真实发生并验证过的坑，不是泛泛而谈。动手改相关模块前先看这里，别重复交学费。

## 1. 跨文档对比页（当前最敏感的产品契约）

### 1.1 当前契约：只生成、只展示「对比结论」（commit `10f6e12`）
- **用户原话定下的需求**：「对比结果的展示只生成对比结论就好了，维度对齐表、方法差异等其他的东西全部砍掉！！！」
- **为什么砍**：原来的三阶段产物（维度对齐表 + 方法差异卡 + 对齐度评分 + 证据墙）在前端 `auto-fit` 网格里被挤成 321px 宽的竖排窄条，文档列只剩 78~109px，单结果高度拉到 8000+px；生成还要串行跑矩阵、差异、对齐度，耗时 40 秒以上且经常出半截失败或裸 JSON。
- **现在的实现（改动对比逻辑前必读，不要回退！）**：
  - 后端 `backend/app/services/compare_service.py`：走 `_generate_conclusion_only` **单次 LLM 调用**产出 Markdown 结论（带证据要点输入，含剥 markdown 代码围栏、拒收裸 JSON 并重试一次的容错），实测生成约 **18 秒**。返回结构里 `matrix=[]`、`differences=[]`、`difference_cards=[]`、`alignment=None`（保留键是为了兼容旧表结构/接口字段，值必须为空）。
  - 前端 `frontend/src/pages/ComparePage.tsx`：只渲染一张 `MarkdownAnswer` 结论卡片，外加「复制结论」「插入第二章」操作；结论里的引用角标点击调 `window.open(fileUrl(ev))` 直接打开对应 PDF 原页。历史记录回读同样只展示结论；导出（问答记录导出）通过 `buildPayload` 传 `comparison: null` 保证导出的内容也只有结论。
  - 测试：相关的 8 个旧契约测试已同步改为新契约断言（断言只产结论、旧结构化字段为空）。
- **红线**：后续 Agent 不要看到 `matrix=[]` 就以为“功能没写完”而好心把表格加回来——置空就是需求本身。展示形式要优化也是在“结论卡”基础上优化排版和可读性。

### 1.2 “开始对比”按钮选中两篇文档后点击没反应（commit `4a2d3fb`）
- **现象**：用户在 `/compare` 选好两篇文档点「开始对比」，页面毫无动静，没有 loading、没有报错提示。
- **根因链**：嵌入接口（SiliconFlow）用了已失效/挂起的 Key 或超时设置过长，后端嵌入请求一直挂起导致接口迟迟不返回甚至 500；同时前端按钮点击后没有**同步立即渲染 loading 状态**，用户看起来就像“按钮坏了没反应”。
- **经验**：
  1. 所有调用外部模型 API 的地方必须显式设置合理超时（如嵌入 `EMBEDDING_TIMEOUT_SECONDS=10`、重排 `RERANK_TIMEOUT_SECONDS=8`）和明确的错误透传，不能裸等 TCP 超时。
  2. 用户点击任何“生成/对比/发送”类按钮后，**第一优先级是同步切换 UI loading 态与防重复点击**，然后才是异步请求；请求失败必须把可读错误展示出来（toast / 内联错误卡），不能静默吞异常。
  3. 自动化脚本点击 React 卡片时注意 **React 18 事件自动批处理（automatic batching）**：在 Playwright/CDP 同一个同步脚本片段里连续 `click()` 两张卡片，状态更新可能被合并导致最终只选中了 1 篇，后续断言全歪。正确做法是**分步点击、每次点击后等待 UI 选中态（class / aria）真正更新，再点「开始对比」**（参考 `.run` 里曾验证过的 `verify_conclusion_only.py` 思路）。

## 2. API Key 与 `.env` 环境变量坑
- **SiliconFlow 新旧 Key 换代**：`sk-` 开头旧 Key 在 **2027-01-01** 被官方废弃，新项目/新账号要用 **`pk-`** 开头的 Key。本项目后端嵌入、重排共用 SiliconFlow Key（`EMBEDDING_API_KEY`，重排 `RERANK_API_KEY` 留空则复用）。
- **“读环境变量里的 KEY 发请求失败，复制纯 KEY 发请求成功”**：
  - 曾查明本机 Windows Machine/User 级环境变量里残留了旧坏 Key（如 `pk-xz...` 或废弃 `sk-`），`python-dotenv` 加载 `.env` 默认 `override=False` 不覆盖已有环境变量，导致服务实际用了旧坏 Key 而不是 `.env` 里的新 Key。
  - 修改 `.env` 后必须 `make stop` 再 `make start` 完全重启后端进程，正在跑的 uvicorn 不会自动重读 `.env`。
  - 诊断只看 `prefix`（前 3 字符）、`len`（长度）、是否含首尾空白，不把完整 Key 打出来。详见 `data-and-keys.md` 第 6 节。

## 3. 展示形式人性化（多轮真实用户反馈沉淀的设计原则）
历经一轮 18 处展示改造（commits `9ef6d90` / `03c208a` / `a775a49` / `1445ea9`），核心教训：
1. **结论先行，别用网格硬塞长文本**：跨文档对齐/证据/长段落内容一旦放进 `auto-fit` 多列网格，每列被挤到两三百像素甚至几十像素宽，中文长段落竖向堆叠极其反人类。长内容一律优先**单列整宽流式布局**。
2. **长文本默认折叠 + 显式展开全文**：问答证据卡、溯源片段、长摘要默认限高/限 3 行，提供「展开全文」交互，避免一屏全是字墙找不到重点。
3. **文件名过长要收口**：卡片标题、角标提示里用短文件名 + `title`（悬浮显示完整文件名），不要让长标题把卡片撑爆或挤成竖排。
4. **结论可读性微操**：长 Markdown 结论按语义分段、标题层级清晰；《文件名》引用过长可替换为短名并悬浮全名；引用角标 `[来源 N]` 做成不撑破行距的醒目小样式（项目里用了橙色上标风格）；相似度/百分比数字旁边要有人话解释（例如 50% 到底是高还是低、说明什么），不要让用户对着干巴巴的分数猜。
5. **生成等待要有过程感**：超过 5 秒的 LLM 任务展示当前阶段说明 + 已用时计时，比干转圈安心得多。
6. **视觉基准与共享样式**：改 UI 先看 `agent-docs/docs/design/index.html` 和 `设计说明.md`。拖拽上传区、筛选条等组件文字在窄屏下要检查横排 flex/grid 最小宽度（`min-width: 0` 与 `flex-shrink`），防止中文被压成「逐字一行」。首页 hero 标题断行要检查避免出现孤字。

## 4. Windows 平台工程深坑（启停脚本 / 包管理 / 终端）
1. **`os.kill(pid, 0)` 在 Windows 不能用**：Linux 下这是标准的“进程是否存在”探测，但在 Windows CPython 里会抛 `OSError: [WinError 87] 参数错误`。曾经因此误判 uvicorn 和 Vite“已退出”，跳过了 `taskkill`，结果 `.run/pids.json` 删了端口还在监听。Windows 查进程存在与否用进程快照（`Get-CimInstance Win32_Process`）或直接看 `taskkill` 返回码，最后以**端口是否还监听**为准。
2. **`.venv\Scripts\python.exe` 是跳转器（launcher）**：Windows 的 venv Python 可执行文件常是壳进程，它会派生真正的 Python 解释器子进程（如托管在 `AppData\Roaming\uv\python\...` 下的 `python.exe`）去跑 uvicorn。真实监听端口的 PID 是子进程，而 `Popen.pid` 拿到的是父壳 PID。所以停止服务**必须 `taskkill /PID <pid> /T /F`（`/T` 连带整棵子进程树）**，并且除了记录 PID 还要留“端口反查监听 PID + 命令行归属校验”的兜底，防止跳转器提前退出后留下孤儿监听进程。
3. **`taskkill` / PowerShell 输出编码崩溃**：中文 Windows 的 `taskkill` 输出是 GBK（cp936）。Python `subprocess.run(..., text=True)` 未加容错时遇到异常字节会抛 `UnicodeDecodeError`；必须传 `errors="replace"`。同理，PowerShell 里读取大量进程 `CommandLine` 转 JSON 时，用 `ConvertTo-Json` 一次拉全表比在 Python 里循环逐个拉起 PowerShell 快得多也稳得多。
4. **PowerShell 下 `pnpm.ps1` 卡死陷阱**：Windows 装完 pnpm 后，`Get-Command pnpm` 常返回 `pnpm.ps1`（ExternalScript）。如果用 PowerShell 脚本 `Start-Process` 启动它，很容易因子进程重定向/执行策略挂起不动（旧 `start-dev.ps1` 就踩过，后来靠找 `pnpm.CMD` 绕过）。**现在的根治方案是不碰 ps1 脚本**：后端直接调 `.venv` 的 python 模块，前端直接调 `node.exe` 跑 `node_modules/vite/bin/vite.js` 绝对路径（`scripts/dev.py` 正是这么干的），Makefile 里跑 pnpm 子命令则用 `corepack pnpm`（cmd 可执行 shim，不经 `.ps1`）。
5. **删 `.venv` 偶发失败**：Windows 上 `Remove-Item -Recurse -Force .venv` 常因文件句柄释放延迟报“目录不是空的”。确认没有占用该 venv 的 python 进程后，用 `cmd.exe /c "rmdir /s /q <绝对路径>"` 重试即可彻底删净。
6. **Makefile 在 Windows 下没有 bash**：本机 GNU Make 默认用 `cmd.exe` 跑 recipe。`VAR=1 cmd`、`if [ -f x ]`、`export VAR=x`（shell 语句）都会报错。环境变量用 Makefile 顶部的 `export VAR := val`；跨目录执行用 `cd dir && cmd`；`@echo` 行别乱加英文双引号（会被原样打印）。此外根目录没有 `pyproject.toml`，在根目录调 uv 跑独立标准库脚本必须写 `uv run --no-project python ...`，否则 uv 会报找不到项目定义或误装环境。
7. **Python 版本不要跟系统默认 3.13 硬刚**：锁定的 `numpy==1.26.4`、`chromadb==0.5.5` 等老版本在 Python 3.13 没有预编译 wheel，用系统 3.13 直接装会掉进源码编译失败的坑。正确做法不是让用户手动去装 Python 3.10，而是把 `requires-python` 限定在 `>=3.10,<3.12` 后交给 **uv 自动下载托管 Python 3.11** 建 `.venv`（已实测删光 `.venv` 后 `uv add` 自动用托管 3.11 安装并全量 670 测试通过）。

## 5. Git 与外部工具环境残留坑
- **工作区常有“不是你改的”脏文件**：本项目由用户 + 多个外部工具/IDE 扩展共同操作，经常出现 `LICENSE`、`__init__.py`、测试文件、`userIdentity.ts`、设计稿 HTML 等被外部进程改了署名或换行符但用户并不打算现在提交的情况。Agent 自作主张 `git add .` 或 `git commit -a` 会把这些改动卷进去；用 `git reset --hard` / `git checkout -- .` 清理工作区则会直接毁掉别人未保存的劳动成果。**唯一安全纪律：显式 `git add <本轮文件>` + `git commit`（不加 `-a`）。**
- **隐藏目录 `.github/` 不一定是 GitHub Actions CI**：本机 `.github/modernize/.runtime/agent-hooks/` 是 VS Code 扩展（`vscjava.migrate-java-to-azure` 应用现代化插件）自动生成的本地 agent 钩子和遥测脚本（写死了 `C:\Users\21372\.vscode\...` 本机路径）。它靠内部 `agent-hooks/.gitignore`（内容 `*`）自我忽略，根 `.gitignore` 也已加 `/.github/modernize/`。不要把它当成项目 CI 提交，也不用去删它。
- **数据文件进过历史怎么办（已彻底解决）**：`backend/data` 早期曾有少量文件被手动 `git add` 推上 GitHub 历史。现已按用户授权用 `git filter-repo --path backend/data/ --invert-paths` 重写全部历史、`--force-with-lease` 强推并清理 reflog，实测从 GitHub 全新 bare clone 全历史 `backend/data` 对象数为 **0**。本地 `.gitignore` 为整目录 `backend/data/`（无 `.gitkeep` 例外）。**以后任何情况下都不要把 `backend/data/` 内文件重新 `git add -f` 入库**。另外注意：仓库历史哈希经重写已与早期评测报告里引用的旧 commit SHA 不同，按 commit message 查提交而不要照旧 SHA checkout。

## 6. 前端配置与评测口径新坑（2026-12-27 实测沉淀）
1. **VS Code 报 tsconfig 弃用但本地 `tsc` 没报错**：本地锁的是 `typescript@5.7.2`，而 VS Code 内置语言服务用 TS 6 系，两者诊断结果不一致。凡用户截图说“编辑器红线/黄线”而命令行 `make typecheck` 全绿，先怀疑编辑器 TS 版本差异，用 `corepack pnpm --package=typescript@6 dlx tsc ...` 在本地重现验证。`tsconfig.json` 现已移除 `baseUrl` 与 `esModuleInterop`（`paths` 改 `./src/*`），不要改回去，更不要加 `ignoreDeprecations`。
2. **重建向量索引后跑评测出现反常低召回**：本项目 chunk_id 按内容哈希生成，重建 collection 后旧 `gold_chunks.jsonl` 里的 chunk_id 全部失配，直接跑会得出 chunk Recall@6≈0.11 的假低分（现存的 `backend/eval/results/real_eval/` 就是这样来的失真报告，**严禁引用**）。必须用 remapped gold（见 `agent-docs/thesis-taskbook-sop.md` 第 3.0 节表格）。此外**不要凭目录名或 PowerShell `.Count` 判断某评测跑没跑 LLM 答案侧**：很多 `*_full` 目录实际是 `--answer-mode retrieval` 产物，`baseline.answer_side` 为 `{}`（PowerShell 对空 PSCustomObject 取 `.Count` 会误返回 1），要用 Python 判 `bool(answer_side)`。详见 `agent-docs/thesis-taskbook-sop.md`。
